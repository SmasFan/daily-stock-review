/* ===== 全站统一导航层（唯一菜单配置来源） =====
   - 桌面顶栏 `.tb`（共享页由 RV.ui.header 生成壳，自包含页由本脚本按 body[data-dsr-title] 生成）
   - 手机底部 5 视图条 + 「更多」面板 + 顶栏品牌标
   - 独立脚本，不依赖 RV / common.js，也不改页面数据逻辑
   - 菜单栏 popover (dsrbar_card.html) 明确排除 */
(function () {
  'use strict';
  const page = (location.pathname.split('/').pop() || 'index.html').toLowerCase();
  if (page === 'dsrbar_card.html' || window.self !== window.top) return;

  // ---- 唯一的导航配置（id / 标签 / 链接 / 手机图标） ----
  const NAV = [
    ['index', '工作台', 'index.html', 'chart-line'],
    ['review', '复盘', 'review.html', 'clipboard-list'],
    ['uptrend', '趋势', 'uptrend.html', 'chart-line'],
    ['mainline', '主线', 'mainline.html', 'bars'],
    ['recommend', '推荐', 'recommend.html', 'bullseye'],
    ['lowval', '低估值', 'lowval.html', 'chart-line'],
    ['institution', '资金', 'institution.html', 'bars'],
    ['macro', '宏观', 'macro.html', 'bars'],
    ['holdings', '持仓', 'holdings.html', 'clipboard-list'],
    ['backtest', '回测', 'backtest.html', 'chart-line'],
    ['tracking', '跟踪', 'tracking.html', 'clipboard-list'],
    ['metals', '期货', 'metals.html', 'bars'],
    ['industry', '产业', 'industry.html', 'bars'],
    ['sim', '模拟盘', 'sim.html', 'gamepad'],
    ['simlive', '实时模拟', 'sim_live.html', 'chart-line'],
    ['divsim', '红利池', 'sim_dividend.html', 'chart-line'],
    ['divsim-kdj', '红利KDJ', 'sim_dividend_kdj.html', 'wave-square'],
    ['binance', '币安 Bot', 'binance.html', 'chart-line'],
    ['watchlist', '自选股', 'watchlist.html', 'bars'],
    ['docs', '说明', 'docs.html', 'clipboard-list'],
  ];
  const QUICK = ['review', 'recommend', 'macro', 'holdings', 'simlive', 'divsim', 'binance'];
  const MAIN = [
    ['index.html', '总览', 'chart-line'],
    ['review.html', '复盘', 'clipboard-list'],
    ['recommend.html', '推荐', 'bullseye'],
    ['sim_live.html', '模拟', 'gamepad'],
    ['#more', '更多', 'bars'],
  ];
  const STANDALONE = ['binance.html', 'perp.html', 'watchlist.html'];
  window.DSR_NAV = { items: NAV, quick: QUICK, main: MAIN };

  // 没引 common.js 的页面用内联 SVG，避免依赖 FontAwesome
  const PATH = {
    'chart-line': 'M3 3v18h18M7 15l4-5 3 3 5-7',
    'clipboard-list': 'M9 4h6v3H9zM6 5h12v15H6zM9 11h6M9 15h4',
    'bullseye': 'M12 3v3M12 18v3M3 12h3M18 12h3M12 8a4 4 0 100 8 4 4 0 000-8zM12 10.5a1.5 1.5 0 100 3 1.5 1.5 0 000-3z',
    'gamepad': 'M7 9h10a4 4 0 014 4l1 4a2 2 0 01-3.6 1.4L17 17H7l-1.4 1.4A2 2 0 012 17l1-4a4 4 0 014-4zM7 12v3M5.5 13.5h3M16 13h.01M18.5 15h.01',
    'bars': 'M4 6h16M4 12h16M4 18h16',
  };
  const I = n => (window.RV && window.RV.ui && window.RV.ui.icon)
    ? window.RV.ui.icon(n)
    : '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
      + 'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
      + '<path d="' + (PATH[n] || PATH['chart-line']) + '"/></svg>';

  const isOn = href => href === page;
  const REPO = '<a class="src" href="https://github.com/SmasFan/daily-stock-review" target="_blank" rel="noopener">项目源码 ↗</a>';

  // 顶栏链接（共享页 .tb 与自包含页生成 .tb 共用同一份渲染）
  function tbQuickHtml(activeId) {
    return QUICK.map(id => {
      const n = NAV.find(x => x[0] === id);
      if (!n) return '';
      return '<a href="' + n[2] + '"' + (id === activeId ? ' class="cur"' : '') + '>' + n[1] + '</a>';
    }).join('');
  }
  function tbPopHtml(activeId) {
    return '<div class="tb-head">页面导航 · 每日复盘工作台</div>'
      + NAV.map(([id, label, href]) =>
        '<a href="' + href + '"' + (id === activeId ? ' class="cur"' : '') + '>' + label + '</a>').join('')
      + REPO;
  }

  function createTb() {
    const body = document.body;
    if (!body || !body.hasAttribute('data-dsr-title')) return null;
    if (document.querySelector('.tb')) return null;
    const title = body.getAttribute('data-dsr-title') || '';
    const sub = body.getAttribute('data-dsr-sub') || '';
    const active = body.getAttribute('data-dsr-active') || '';
    const div = document.createElement('div');
    div.innerHTML = '<div class="tb" data-active="' + active + '">'
      + '<button class="tb-btn" id="tb-nav-btn" aria-expanded="false">导航</button>'
      + '<span class="tb-title">' + title + '</span>'
      + '<div class="tb-quick" data-tb-quick></div>'
      + '<span class="tb-sp"></span>'
      + '<span class="tb-meta">' + (sub ? '<span class="sub">' + sub + '</span>' : '') + '</span>'
      + '<div class="tb-pop" id="tb-nav-pop"></div>'
      + '</div>';
    const tb = div.firstChild;
    body.insertBefore(tb, body.firstChild);
    return tb;
  }

  // 填充顶栏导航 + 绑定交互（幂等）
  function syncTopbar() {
    const tb = document.querySelector('.tb');
    if (!tb) return;
    if (tb.parentElement !== document.body) document.body.insertBefore(tb, document.body.firstChild);
    const active = tb.getAttribute('data-active') || '';
    const quick = tb.querySelector('[data-tb-quick]');
    if (quick && !quick.dataset.filled) {
      quick.innerHTML = tbQuickHtml(active);
      quick.dataset.filled = '1';
    }
    const pop = tb.querySelector('.tb-pop');
    if (pop && !pop.dataset.filled) {
      pop.id = 'tb-nav-pop';
      pop.innerHTML = tbPopHtml(active);
      pop.dataset.filled = '1';
    }
    const btn = tb.querySelector('.tb-btn');
    if (!btn) return;
    if (!btn.__bound) {
      btn.__bound = true;
      const toggle = on => {
        if (!pop) return;
        pop.classList.toggle('show', on);
        btn.setAttribute('aria-expanded', String(on));
      };
      btn.addEventListener('click', e => {
        e.stopPropagation();
        toggle(!(pop && pop.classList.contains('show')));
      });
      if (!window.__dsrNavDocBound) {
        window.__dsrNavDocBound = true;
        const closeAll = () => {
          const b = document.getElementById('tb-nav-btn');
          const p = document.getElementById('tb-nav-pop');
          if (p) p.classList.remove('show');
          if (b) b.setAttribute('aria-expanded', 'false');
        };
        document.addEventListener('click', e => {
          const p = document.getElementById('tb-nav-pop');
          const b = document.getElementById('tb-nav-btn');
          if (!p || !b) return;
          if (!p.contains(e.target) && !b.contains(e.target)) closeAll();
        });
        document.addEventListener('keydown', e => { if (e.key === 'Escape') closeAll(); });
        document.addEventListener('click', e => {
          // 自包含页导航用原生事件冒泡关闭，无需重复绑定
          if (e.target.closest && e.target.closest('.tb-pop')) {
            const p = document.getElementById('tb-nav-pop');
            if (p && p.classList.contains('show') && e.target.closest('.tb-pop a')) {
              p.classList.remove('show');
            }
          }
        });
      }
    }
  }

  const barHtml = MAIN.map(([href, label, icon]) => href === '#more'
    ? '<button class="sfx-tab" id="sfx-more-btn" type="button">' + I(icon) + '<span>' + label + '</span></button>'
    : '<a class="sfx-tab' + (isOn(href) ? ' on' : '') + '" href="' + href + '">'
      + I(icon) + '<span>' + label + '</span></a>').join('');
  const sheetHtml = NAV.map(([, label, href, icon]) =>
    '<a class="' + (isOn(href) ? 'on' : '') + '" href="' + href + '">'
    + I(icon) + '<span>' + label + '</span></a>').join('')
    + '<a class="repo" href="https://github.com/SmasFan/daily-stock-review" target="_blank" rel="noopener">项目源码 ↗</a>';

  function brand() {
    const tb = document.querySelector('.tb');
    if (!tb || tb.querySelector('.sfx-brand')) return;
    const b = document.createElement('div');
    b.className = 'sfx-brand';
    b.innerHTML = '<span class="sfx-mark" aria-hidden="true"></span><strong>每日复盘</strong>';
    tb.insertBefore(b, tb.firstChild);
    const clk = document.createElement('span');
    clk.className = 'sfx-clock';
    const tick = () => {
      const d = new Date();
      clk.textContent = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
    };
    tick(); setInterval(tick, 30000);
    tb.appendChild(clk);
  }

  function mount() {
    if (!document.body || document.querySelector('.sfx-tabbar')) {
      // 顶栏可能晚于页面数据渲染（RV.ui.header 异步调用），仍需同步
      syncTopbar(); brand();
      return;
    }
    // 自包含页先补统一顶栏（桌面与共享页同一套 .tb）
    if (STANDALONE.indexOf(page) >= 0) {
      document.body.classList.add('sfx-has-nav');
      createTb();
    }
    syncTopbar();
    brand();
    const bar = document.createElement('nav');
    bar.className = 'sfx-tabbar';
    bar.setAttribute('aria-label', '视图切换');
    bar.innerHTML = barHtml;
    const ov = document.createElement('div');
    ov.className = 'sfx-overlay';
    const sheet = document.createElement('div');
    sheet.className = 'sfx-sheet';
    sheet.innerHTML = '<div class="sfx-sheet-head"><span>全部页面</span>'
      + '<button type="button" id="sfx-sheet-close">关闭</button></div>'
      + '<div class="sfx-links">' + sheetHtml + '</div>';
    document.body.appendChild(bar);
    document.body.appendChild(ov);
    document.body.appendChild(sheet);
    const close = () => { sheet.classList.remove('open'); ov.classList.remove('show'); };
    const more = bar.querySelector('#sfx-more-btn');
    if (more) more.addEventListener('click', () => {
      sheet.classList.toggle('open');
      ov.classList.toggle('show');
    });
    ov.addEventListener('click', close);
    sheet.querySelector('#sfx-sheet-close').addEventListener('click', close);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  }

  if (document.body) mount(); else document.addEventListener('DOMContentLoaded', mount);
  // RV.ui.header() 在 setTimeout(0) 里才把 .tb 提到 body，补同步
  setTimeout(syncTopbar, 0);
  setTimeout(syncTopbar, 50);
  setTimeout(() => { syncTopbar(); brand(); }, 250);
  setTimeout(syncTopbar, 600);
  // 异步渲染出来的 .tb 也能自动补齐导航
  if (window.MutationObserver) {
    const mo = new MutationObserver(() => {
      if (document.querySelector('.tb:not([data-filled])')) {
        syncTopbar(); brand();
      }
      // 用标记避免每次观察器自身又触发循环
      const tb = document.querySelector('.tb');
      if (tb && !tb.dataset.filled) {
        tb.dataset.filled = '1';
        syncTopbar(); brand();
      }
    });
    if (document.body) mo.observe(document.body, { childList: true, subtree: true });
    else document.addEventListener('DOMContentLoaded', () => mo.observe(document.body, { childList: true, subtree: true }));
  }
  window.addEventListener('load', () => { syncTopbar(); brand(); });
})();
