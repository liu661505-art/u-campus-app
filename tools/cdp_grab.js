// 通过 Chrome DevTools Protocol 读取浏览器里的登录态（Cookie + sessionStorage/localStorage）
// 用法: node tools/cdp_grab.js [端口] [输出文件]
const fs = require('fs');

const PORT = process.argv[2] || '9222';
const OUT = process.argv[3] || 'session_dump.json';
const BASE = `http://127.0.0.1:${PORT}`;

class Client {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.id = 0;
    this.pending = new Map();
    this.ready = new Promise((resolve, reject) => {
      this.ws.onopen = () => resolve();
      this.ws.onerror = (e) => reject(new Error('ws error'));
    });
    this.ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        resolve(msg.result ?? msg.error ?? {});
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve) => {
      this.pending.set(id, { resolve });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  close() { try { this.ws.close(); } catch {} }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const version = await (await fetch(`${BASE}/json/version`)).json();
  console.log('浏览器:', version.Browser);

  // 1) 浏览器级：取所有 Cookie
  const browser = new Client(version.webSocketDebuggerUrl);
  await browser.ready;
  let cookies = [];
  for (const method of ['Storage.getCookies', 'Network.getAllCookies']) {
    const res = await browser.send(method);
    if (res && Array.isArray(res.cookies)) { cookies = res.cookies; break; }
  }
  const unipus = cookies.filter((c) => (c.domain || '').includes('unipus'));
  console.log(`Cookie 总数 ${cookies.length}，unipus 相关 ${unipus.length}`);
  unipus.forEach((c) => console.log(`  ${c.domain} ${c.name} = ${String(c.value).slice(0, 18)}…`));
  browser.close();

  // 2) 页面级：打开一个 U校园 标签，读 sessionStorage / localStorage
  const created = await (await fetch(`${BASE}/json/new?https://uai.unipus.cn/portal`, { method: 'PUT' })).json();
  await sleep(6000);
  const page = new Client(created.webSocketDebuggerUrl);
  await page.ready;
  await page.send('Runtime.enable');

  const expr = `JSON.stringify({
    session: Object.fromEntries(Object.entries(sessionStorage)),
    local: Object.fromEntries(Object.entries(localStorage)),
    cookie: document.cookie
  })`;
  const res = await page.send('Runtime.evaluate', { expression: expr, returnByValue: true });
  let storage = {};
  try {
    storage = JSON.parse(res.result.value);
  } catch (e) {
    console.log('读取存储失败:', JSON.stringify(res).slice(0, 200));
  }
  console.log('sessionStorage 键:', Object.keys(storage.session || {}));
  console.log('localStorage 键:', Object.keys(storage.local || {}));
  page.close();

  fs.writeFileSync(OUT, JSON.stringify({
    cookies: unipus,
    allCookieNames: cookies.map((c) => c.name),
    storage,
  }, null, 2), 'utf8');
  console.log('已写入', OUT);
}

main().catch((e) => { console.error('失败:', e.message); process.exit(1); });
