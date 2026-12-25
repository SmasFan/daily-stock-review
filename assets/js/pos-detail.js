/* 持仓详情弹窗：网页和卡片共用。持仓行加 data-pos="encodeURIComponent(JSON)" 即可点击查看。 */
(function () {
  if (window.openPosDetail) return;
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function fin(v) { return v != null && v !== '' && isFinite(Number(v)); }
  function pick(o, keys) { for (var i = 0; i < keys.length; i++) { var v = o[keys[i]]; if (v != null && v !== '') return v; } return null; }
  function fnum(v, d) { if (!fin(v)) return '--'; return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d == null ? 2 : d, maximumFractionDigits: d == null ? 2 : d }); }
  function fprice(v) { if (!fin(v)) return '--'; var n = Math.abs(Number(v)); var d = n < 5 ? 4 : (n < 100 ? 3 : 2); return Number(v).toLocaleString('zh-CN', { maximumFractionDigits: d }); }
  function fpct(v) { if (!fin(v)) return '--'; var n = Number(v); return (n > 0 ? '+' : '') + n.toFixed(2) + '%'; }
  function fcls(v) { if (!fin(v)) return ''; var n = Number(v); return n > 0 ? 'up' : (n < 0 ? 'down' : ''); }
  function tsText(v) {
    if (v == null || v === '') return '';
    if (typeof v === 'number' || /^\d+(\.\d+)?$/.test(String(v))) {
      var n = Number(v); if (n < 1e12) n *= 1000;
      var d = new Date(n); if (isNaN(d.getTime())) return String(v);
      return d.toLocaleString('zh-CN', { hour12: false, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    }
    var d2 = new Date(v); if (!isNaN(d2.getTime())) return d2.toLocaleString('zh-CN', { hour12: false, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    return String(v);
  }
  function injectCss() {
    if (document.getElementById('pd-style')) return;
    var st = document.createElement('style'); st.id = 'pd-style';
    st.textContent =
      '.pd-ov{position:fixed;inset:0;background:rgba(15,23,42,.5);z-index:2147483000;display:flex;align-items:center;justify-content:center;padding:16px}' +
      '.pd-box{width:min(390px,100%);max-height:84vh;overflow:auto;background:#fff;color:#111827;border-radius:14px;box-shadow:0 18px 50px rgba(0,0,0,.28);font:13px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}' +
      '.pd-head{display:flex;align-items:center;gap:8px;padding:13px 16px;border-bottom:1px solid #e5e7eb;position:sticky;top:0;background:#fff;border-radius:14px 14px 0 0}' +
      '.pd-name{font-size:15px;font-weight:800}.pd-code{font-size:11px;color:#6b7280;font-weight:500}' +
      '.pd-tag{font-size:11px;font-weight:700;padding:1px 7px;border-radius:999px;background:#eef2ff;color:#3730a3}.pd-tag.s{background:#fef2f2;color:#b91c1c}' +
      '.pd-x{margin-left:auto;border:0;background:#f3f4f6;border-radius:8px;width:28px;height:28px;font-size:16px;line-height:1;cursor:pointer;color:#374151}' +
      '.pd-kv{display:grid;grid-template-columns:1fr 1fr;gap:9px 14px;padding:13px 16px 16px}' +
      '.pd-kv>div{min-width:0}.pd-kv .k{font-size:11px;color:#6b7280}.pd-kv .v{font-weight:700;font-variant-numeric:tabular-nums;word-break:break-word}' +
      '.pd-kv .v.up{color:#dc2626}.pd-kv .v.down{color:#16a34a}.pd-kv .v.wide{grid-column:1/-1}';
    document.head.appendChild(st);
  }
  function parse(raw) {
    if (raw && typeof raw === 'object') return raw;
    if (!raw) return {};
    try { return JSON.parse(decodeURIComponent(raw)); } catch (e) {}
    try { return JSON.parse(raw); } catch (e) { return {}; }
  }
  function rowsOf(o) {
    var sideRaw = String(pick(o, ['side', 'direction']) || '').toLowerCase();
    var isShort = sideRaw === 'short' || sideRaw === '空' || sideRaw === 'sell';
    var cost = pick(o, ['cost', 'avg', 'entry', 'buy_price', 'buyPrice', 'cost_price']);
    var price = pick(o, ['price', 'last', 'last_close', 'close']);
    var qty = pick(o, ['shares', 'qty', 'amt']);
    var notional = pick(o, ['notional', 'value', 'market_value']);
    var pnl = pick(o, ['pnl', 'float_pnl', 'unrealized', 'pnl_usd']);
    var pnlPct = pick(o, ['pnl_pct', 'pnlPct', 'profit_pct', 'ret_pct']);
    var sgn = isShort ? -1 : 1;
    if (!fin(pnlPct) && fin(cost) && fin(price) && Number(cost) > 0) pnlPct = (Number(price) / Number(cost) - 1) * 100 * sgn;
    if (!fin(notional) && fin(qty) && fin(price)) notional = Number(qty) * Number(price);
    if (!fin(pnl) && fin(pnlPct) && fin(notional)) pnl = Number(notional) * Number(pnlPct) / 100;
    if (!fin(pnl) && fin(cost) && fin(price) && fin(qty)) pnl = (Number(price) - Number(cost)) * Number(qty) * sgn;
    var opened = pick(o, ['opened', 'opened_at', 'open_time', 'buy_time', 'entry_time', 'ts']);
    var buyDate = pick(o, ['buy_date']);
    if (buyDate && !opened) opened = buyDate;
    var hold = pick(o, ['holdText', 'hold_text', 'holdHours', 'hold_hours']);
    if (hold != null && /^\d+(\.\d+)?$/.test(String(hold))) hold = Number(hold) + 'h';
    if (hold == null && opened) {
      var od = new Date(typeof opened === 'number' || /^\d+$/.test(String(opened)) ? (Number(opened) < 1e12 ? Number(opened) * 1000 : Number(opened)) : opened);
      if (!isNaN(od.getTime())) { var hrs = (Date.now() - od.getTime()) / 3600000; if (hrs >= 0) hold = hrs >= 24 ? Math.floor(hrs / 24) + 'd' + Math.floor(hrs % 24) + 'h' : hrs.toFixed(1) + 'h'; }
    }
    var rows = [];
    function add(k, v, c, wide) { if (v != null && v !== '' && v !== '--') rows.push({ k: k, v: v, c: c || '', wide: !!wide }); }
    add('方向', isShort ? '空' : (sideRaw ? '多' : ''));
    add('策略', pick(o, ['strategy', 'kind', '_k', 'pool', 'session']));
    add('成本价 / 买入价', fin(cost) ? fprice(cost) : '', '');
    add('现价', fin(price) ? fprice(price) : '');
    add('数量', fin(qty) ? fnum(qty, Math.abs(Number(qty)) < 1 ? 4 : (Number.isInteger(Number(qty)) ? 0 : 2)) : '');
    add('市值 / 名义', fin(notional) ? fnum(notional, 2) + (pick(o, ['notional']) != null ? 'U' : '') : '');
    add('保证金', fin(o.margin) ? fnum(o.margin, 2) + 'U' : '');
    add('杠杆', fin(pick(o, ['lev', 'leverage'])) ? fnum(pick(o, ['lev', 'leverage']), 0) + 'x' : '');
    add('浮盈亏', fin(pnl) ? (Number(pnl) > 0 ? '+' : '') + fnum(pnl, 2) + (fin(notional) && pick(o, ['shares']) != null ? '元' : 'U') : '', fcls(pnl));
    add('浮盈亏%', fin(pnlPct) ? fpct(pnlPct) : '', fcls(pnlPct));
    add('止损', fin(pick(o, ['sl', 'stop', 'stop_atr', 'stop_ma', 'stop_price'])) ? fprice(pick(o, ['sl', 'stop', 'stop_atr', 'stop_ma', 'stop_price'])) : '', 'down');
    add('止盈', fin(pick(o, ['tp', 'take_profit', 'target'])) ? fprice(pick(o, ['tp', 'take_profit', 'target'])) : '', 'up');
    add('买入 / 开仓时间', opened ? tsText(opened) : '', '', true);
    add('持有时间', hold);
    add('当日涨跌', fin(pick(o, ['last_chg', 'dayChange', 'day_chg'])) ? fpct(pick(o, ['last_chg', 'dayChange', 'day_chg'])) : '', fcls(pick(o, ['last_chg', 'dayChange', 'day_chg'])));
    add('周涨跌', fin(pick(o, ['weekChange', 'week_chg'])) ? fpct(pick(o, ['weekChange', 'week_chg'])) : '', fcls(pick(o, ['weekChange', 'week_chg'])));
    add('月涨跌', fin(pick(o, ['monthChange', 'month_chg'])) ? fpct(pick(o, ['monthChange', 'month_chg'])) : '', fcls(pick(o, ['monthChange', 'month_chg'])));
    add('峰值', fin(o.peak) ? (Math.abs(Number(o.peak)) <= 2 ? fpct(Number(o.peak) * 100) : fpct(o.peak)) : '');
    add('档位', fin(o.lots) ? fnum(o.lots, 0) : '');
    add('RSI', fin(o.rsi) ? fnum(o.rsi, 1) : '');
    add('AI 评分', fin(o.ai) ? fnum(Number(o.ai) * 100, 0) + '%' : '');
    var note = pick(o, ['desc', 'reason', 'note']);
    add('备注', note, '', true);
    return { rows: rows, isShort: isShort, name: pick(o, ['name', 'cn', 'symbol', 'sym', 'code']) || '持仓详情', code: pick(o, ['code', 'symbol', 'sym']) || '' };
  }
  window.openPosDetail = function (raw) {
    var o = parse(raw); var d = rowsOf(o); injectCss();
    var old = document.getElementById('pd-ov'); if (old) old.remove();
    var kv = d.rows.map(function (r) { return '<div' + (r.wide ? ' style="grid-column:1/-1"' : '') + '><div class="k">' + esc(r.k) + '</div><div class="v ' + r.c + '">' + esc(r.v) + '</div></div>'; }).join('');
    var html = '<div class="pd-ov" id="pd-ov"><div class="pd-box" role="dialog" aria-modal="true"><div class="pd-head"><span class="pd-name">' + esc(d.name) + '</span>' +
      (d.code && d.code !== d.name ? '<span class="pd-code">' + esc(d.code) + '</span>' : '') +
      (o.side ? '<span class="pd-tag' + (d.isShort ? ' s' : '') + '">' + (d.isShort ? '空' : '多') + '</span>' : '') +
      '<button class="pd-x" aria-label="关闭">×</button></div><div class="pd-kv">' + (kv || '<div style="grid-column:1/-1;color:#6b7280">暂无更多数据</div>') + '</div></div></div>';
    document.body.insertAdjacentHTML('beforeend', html);
    var ov = document.getElementById('pd-ov');
    function close() { ov.remove(); document.removeEventListener('keydown', onKey); }
    function onKey(e) { if (e.key === 'Escape') close(); }
    ov.addEventListener('click', function (e) { if (e.target === ov) close(); });
    ov.querySelector('.pd-x').addEventListener('click', close);
    document.addEventListener('keydown', onKey);
  };
  window.pdAttr = function (o) { try { return 'data-pos="' + encodeURIComponent(JSON.stringify(o)) + '"'; } catch (e) { return ''; } };
  document.addEventListener('click', function (e) {
    var row = e.target.closest ? e.target.closest('[data-pos]') : null;
    if (!row) return;
    var inner = e.target.closest ? e.target.closest('a,button,[onclick]') : null;
    if (inner && inner !== row && row.contains(inner)) return;
    window.openPosDetail(row.getAttribute('data-pos'));
  });
})();
