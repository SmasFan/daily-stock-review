#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一 LLM 决策路由（交易 9B，辅助分析 27B）。

对比实测（3 张卷 × 3 模型，9 次全部 JSON 合规）：
  - 交易决策（gate / bn_gate / candidates）固定走本地 Qwen3.5 9B，
    适合短 JSON 和盘中低延迟，不让辅助模型直接决定开平仓。
  - 辅助分析（macro / stock_news / bn_review）固定走本地 Qwen3.8 27B，
    只提供宏观、消息和复盘意见；调用方不得把这些结果当作直接交易指令。

通道：全部经本机 Magpie OpenAI 兼容端点 http://127.0.0.1:3425/v1
      （apiKey=magpie；group/* 纯本地，workbuddy/* 云端）。
      不依赖 Pi 进程，也不读 .env；launchd / nohup 起的子进程都能直接用。
降级：Magpie 不可达 → 本地直连 ollama（纯本地）；云端宏观失败 → 本地初稿。

用法：
    from llm_router import chat, route_of
    content, backend = chat("macro", system, user, expect_json=True)
    content, backend = chat("bn_gate", system, user, expect_json=True)
"""
import json
import os
import sys
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE_DIR, "config", "llm_routing.json")
LOG = os.path.join(BASE_DIR, "data", "llm_route_log.jsonl")

MAGPIE_URL = os.environ.get("DSR_MAGPIE_URL", "http://127.0.0.1:3425/v1")
MAGPIE_KEY = os.environ.get("DSR_MAGPIE_KEY", "magpie")
OLLAMA_URL = os.environ.get("DSR_OLLAMA", "http://localhost:11434")

# 内置默认（config/llm_routing.json 可覆盖；环境变量优先级最高）
DEFAULT_ROUTES = {
    "macro": {
        "model": "ollama/qwen3.8:27b-q4_K_M",
        "tier": "local", "web": False, "timeout": 120, "max_tokens": 1600,
        "fallback": "none", "label": "本地 Qwen3.8 27B（宏观辅助分析）",
    },
    "gate": {
        "model": "ollama/qwen3.5:9b",
        "tier": "local", "web": False, "timeout": 45, "max_tokens": 700,
        "fallback": "none", "label": "本地 Qwen3.5 9B（闸门）",
    },
    "bn_gate": {
        "model": "ollama/qwen3.5:9b",
        "tier": "local", "web": False, "timeout": 45, "max_tokens": 700,
        "fallback": "none", "label": "本地 Qwen3.5 9B（币安闸门）",
    },
    "candidates": {
        "model": "ollama/qwen3.5:9b",
        "tier": "local", "web": False, "timeout": 60, "max_tokens": 900,
        "fallback": "none", "label": "本地 Qwen3.5 9B（交易决策/候选）",
    },
    "stock_news": {
        "model": "ollama/qwen3.8:27b-q4_K_M",
        "tier": "local", "web": False, "timeout": 150, "max_tokens": 1200,
        "fallback": "none", "label": "本地 Qwen3.8 27B（消息辅助分析）",
    },
    "bn_review": {
        "model": "ollama/qwen3.8:27b-q4_K_M",
        "tier": "local", "web": False, "timeout": 180, "max_tokens": 1600,
        "fallback": "none", "label": "本地 Qwen3.8 27B（复盘辅助分析）",
    },
}

# 环境变量覆盖（便于临时切模型，不改文件）
ENV_MODEL = {
    "macro": "DSR_MACRO_MODEL",
    "gate": "DSR_DECISION_MODEL",
    "bn_gate": "DSR_DECISION_MODEL",
    "candidates": "DSR_DECISION_MODEL",
    "stock_news": "DSR_AUX_MODEL",
    "bn_review": "DSR_AUX_MODEL",
}
# 强制纯本地：设 1 后连宏观都不出网（隐私/断网场景）
LOCAL_ONLY = os.environ.get("DSR_LLM_LOCAL_ONLY", "0").lower() in ("1", "true", "yes", "on")


def _load_config():
    routes = {k: dict(v) for k, v in DEFAULT_ROUTES.items()}
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        for k, v in (cfg.get("routes") or {}).items():
            if k in routes and isinstance(v, dict):
                routes[k].update(v)
    except (OSError, ValueError):
        pass
    for kind, env in ENV_MODEL.items():
        val = os.environ.get(env)
        if val:
            routes[kind]["model"] = val
            routes[kind]["tier"] = "local" if ("group/" in val or "ollama/" in val or "/" not in val) else "cloud"
    if LOCAL_ONLY:
        for k in routes:
            routes[k]["tier"] = "local"
            # ENV_MODEL 覆盖过（如 macro_local.py 传 ollama/...）就不再替换，但仍统一标签
            if routes[k]["model"].startswith(("workbuddy/", "auto/", "commandcode/")):
                routes[k]["model"] = os.environ.get("DSR_LOCAL_MODEL", "group/local-all")
            routes[k]["label"] = "本地初稿（强制纯本地）"
    return routes


def route_of(kind):
    """返回该决策类型的路由配置（未知类型按本地短决策处理，绝不出网）。"""
    r = _load_config().get(kind)
    if r is None:
        r = dict(_load_config().get("gate", DEFAULT_ROUTES["gate"]))
        r["label"] = "本地（默认）"
    return r


def _log(kind, model, served, backend, latency, ok, err=""):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind,
               "model": model, "served": served, "backend": backend,
               "latency_s": round(latency, 2), "ok": bool(ok), "err": err[:160]}
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _chat_magpie(model, system, user, timeout, max_tokens):
    body = json.dumps({
        "model": model, "stream": False,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.2, "max_tokens": max_tokens,
        "reasoning_effort": "none",   # 本地组 thinking off，避免 content 被 reasoning 吃空
    }).encode()
    req = urllib.request.Request(MAGPIE_URL + "/chat/completions", data=body, headers={
        "Authorization": "Bearer " + MAGPIE_KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
        served = r.headers.get("X-Magpie-Model") or r.headers.get("x-magpie-model") or model
    content = (d["choices"][0]["message"]["content"] or "").strip()
    if not content:
        raise RuntimeError("空 content（finish_reason=%s）" % d["choices"][0].get("finish_reason"))
    return content, served


def _chat_ollama(system, user, timeout, max_tokens, model=None):
    model = model or os.environ.get("DSR_LOCAL_MODEL", "qwen3.8:27b-q4_K_M")
    model = model.removeprefix("ollama/")
    body = json.dumps({
        "model": model, "stream": False,
        "think": False,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "format": "json",
        "options": {"num_predict": max_tokens, "temperature": 0.2, "num_ctx": 16384},
    }).encode()
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    content = (d.get("message") or {}).get("content") or ""
    if not content.strip():
        raise RuntimeError("ollama 空 content")
    return content, "ollama/" + model


def chat(kind, system, user, expect_json=True, timeout=None, meta=None):
    """按决策类型路由一次 LLM 调用，返回 (content, backend)。

    backend 形如 ollama/qwen3.5:9b 或 ollama/qwen3.8:27b-q4_K_M。
    交易类 kind 返回 9B，辅助分析类 kind 返回 27B。
    expect_json=True 时会校验返回能抠出 JSON（容错 ```json 包裹）。
    """
    r = route_of(kind)
    tmo = timeout or r["timeout"]
    maxtok = r["max_tokens"]
    model = r["model"]
    t0 = time.time()
    errs = []

    def _ok(c):
        if not c or not c.strip():
            return False
        if not expect_json:
            return True
        try:
            json_of(c)
            return True
        except Exception as e:
            errs.append("JSON非法(%s)" % str(e)[:60])
            return False

    # 本地路由直接访问 Ollama，避免 CommandCode/Magpie 额度或网络状态影响交易判断。
    local_model = r.get("local_model") or model
    if r.get("tier") == "local":
        try:
            c, served = _chat_ollama(system, user, tmo, maxtok, local_model)
            if _ok(c):
                backend = served
                _log(kind, local_model, served, backend, time.time() - t0, True)
                return c, backend
            errs.append("ollama 内容不合格")
        except Exception as e:
            errs.append("ollama %s: %s" % (local_model, str(e)[:100]))
        _log(kind, local_model, "", "failed", time.time() - t0, False, "; ".join(errs))
        raise RuntimeError("LLM 路由 %s 本地失败: %s" % (kind, "; ".join(errs)))

    try:
        c, served = _chat_magpie(model, system, user, tmo, maxtok)
        if _ok(c):
            backend = served if served == model else "%s → %s" % (model, served)
            _log(kind, model, served, backend, time.time() - t0, True)
            return c, backend
        errs.append("magpie %s 内容不合格" % model)
    except Exception as e:
        errs.append("magpie %s: %s" % (model, str(e)[:100]))

    # 降级：一律回纯本地（宏观此时只算「初稿」，由 backend 显式标记）
    try:
        c, served = _chat_ollama(system, user, tmo, maxtok, local_model)
        if _ok(c):
            backend = ("local-draft: " + served) if r["tier"] == "cloud" else (served + " (fallback)")
            _log(kind, model, served, backend, time.time() - t0, True, "; ".join(errs))
            return c, backend
        errs.append("ollama 内容不合格")
    except Exception as e:
        errs.append("ollama: %s" % str(e)[:100])

    _log(kind, model, "", "failed", time.time() - t0, False, "; ".join(errs))
    raise RuntimeError("LLM 路由 %s 全部失败: %s" % (kind, "; ".join(errs)))


def json_of(text):
    """从 LLM 返回里抠 JSON 对象（容错 ```json 包裹 / 前后废话）。"""
    import re as _re
    if isinstance(text, (dict, list)):
        return text
    if not text or not str(text).strip():
        raise ValueError("空返回")
    t = str(text).strip()
    if "```" in t:
        m = _re.search(r"```(?:json)?\s*([\s\S]*?)```", t)
        if m:
            t = m.group(1).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("无 JSON")
    return json.loads(t[i:j + 1])


def summary():
    """给页面/CLI 看的当前路由表。"""
    return {k: {"model": v["model"], "tier": v["tier"], "web": v["web"],
                "label": v["label"]} for k, v in _load_config().items()}


if __name__ == "__main__":
    print(json.dumps(summary(), ensure_ascii=False, indent=2))
