// Inline in standalone documents so file:// pages work without a server.
(() => {
  'use strict';
  const names = __HDA_NAMES__;
  /*__SCHEDULE__*/
  const widget = document.currentScript.closest('#hda-office-context');
  const root = widget || document.documentElement;
  let panel, trigger;
  const controller = watchTheme(names, 'healthdesk.theme.v1', ({active, choice, boundary}) => {
    root.dataset.hdaTheme = active;
    if (trigger) {
      const label = '主题 · ' + names[active];
      trigger.querySelector('span').textContent = label;
      trigger.title = label + (choice ? '，手动选择至 ' + boundary : '，自动切换');
      trigger.setAttribute('aria-label', trigger.title);
      for (const option of panel.querySelectorAll('[data-choice]')) {
        option.setAttribute('aria-pressed', String(option.dataset.choice === (choice || '')));
      }
      panel.querySelector('p').textContent = choice
        ? '已手动选择' + names[active] + '，' + boundary + ' 恢复自动切换。'
        : '正在使用' + names[active] + '，' + boundary + ' 自动切换。';
    }
  });

  function mount() {
    const host = document.createElement('div');
    host.id = 'hda-theme-switch';
    const shadow = host.attachShadow({mode: 'open'});
    const options = Object.entries(names).map(([id, name]) =>
      `<button data-choice="${id}" data-hda-theme="${id}"><i></i>${name}</button>`).join('');
    shadow.innerHTML = `
      <style>
        __HDA_SWATCHES__
        :host{display:flex;justify-content:flex-end;padding:12px 16px 18px;
          font:14px/1.5 "Microsoft YaHei UI","PingFang SC",system-ui,sans-serif;color:var(--ink)}
        button{display:flex;align-items:center;justify-content:center;gap:8px;cursor:pointer;
          border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);
          font:inherit;font-weight:550;padding:9px 13px}
        button:hover{border-color:var(--brand)}
        button:focus-visible{outline:3px solid var(--brand);outline-offset:2px}
        #toggle{border-radius:24px;box-shadow:0 3px 14px #071f3212}
        svg{width:20px;height:20px;stroke:var(--brand);stroke-width:1.8;fill:none}
        dialog{box-sizing:border-box;width:min(370px,92vw);padding:22px;border:1px solid var(--line);
          border-radius:18px;box-shadow:0 20px 70px #09132236;background:var(--card);color:var(--ink)}
        dialog::backdrop{background:#08172c66}
        h2{display:flex;align-items:center;justify-content:space-between;font-size:19px;margin:0 0 15px}
        #close{padding:0;line-height:30px;width:32px;font-size:21px;font-weight:400}
        .options{display:grid;grid-template-columns:1fr 1fr;gap:10px}
        [data-choice]{background:var(--bg);padding:12px 4px;position:relative}
        i{width:16px;height:16px;border-radius:100%;background:var(--brand)}
        [aria-pressed=true]{box-shadow:0 0 0 2px var(--brand);border-color:var(--card)}
        [aria-pressed=true] i::before{content:'✓';color:var(--on);display:block;line-height:16px;font-size:12px}
        .auto{grid-column:1/-1;font-size:13px}
        p{font-size:13px;margin:18px 0 0;color:var(--muted)}
        @media(min-width:1340px){
          :host(:not([data-widget])){position:fixed;right:16px;bottom:20px;z-index:25;padding:0}
          :host(:not([data-widget])) #toggle{padding:11px}
          :host(:not([data-widget])) #toggle span{display:none}
        }
        @media print{:host{display:none}}
      </style>
      <button id="toggle" aria-haspopup="dialog">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 2a10 10 0 0 0 0 20c2 0 2.7-1.7 2-3.2-1.2-2.3 0-3.8 2.2-3.8H18c6 0 6-13-6-13Z"/>
          <circle cx="7" cy="12" r="1"/><circle cx="10" cy="7.8" r="1"/><circle cx="16" cy="8" r="1"/>
        </svg><span></span>
      </button>
      <dialog aria-labelledby="theme-title">
        <h2 id="theme-title">界面主题<button id="close" aria-label="关闭">×</button></h2>
        <div class="options">
          ${options}
          <button class="auto" data-choice=""><i></i>自动　07:00 林间薄荷 · 19:00 极夜星河</button>
        </div>
        <p aria-live="polite"></p>
      </dialog>`;
    if (widget) host.dataset.widget = '';
    (widget || document.body).append(host);
    trigger = shadow.getElementById('toggle');
    panel = shadow.querySelector('dialog');
    trigger.onclick = () => {controller.sync(); panel.showModal()};
    shadow.getElementById('close').onclick = () => panel.close();
    panel.addEventListener('click', event => {
      const option = event.target.closest('[data-choice]');
      if (option) {
        controller.select(option.dataset.choice || null);
        panel.close();
      }
      else if (event.target === panel) {
        const box = panel.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right ||
            event.clientY < box.top || event.clientY > box.bottom) panel.close();
      }
    });
    controller.sync();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once:true});
  else mount();
})();
