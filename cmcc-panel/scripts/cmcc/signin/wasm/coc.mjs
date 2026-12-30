// coc aurora 加密工具：用页面自带 wasm（wheel）生成 cocEnContent + coc-aurora
// 用法: node aurora.mjs '<cookie_coc>' '<payload JSON string>'
import fs from 'fs';
import path from 'path';

const COOKIE = process.argv[2] || '';
const API = process.argv[3] || '/coc/activities/prize/clockIn';
const PAYLOAD = process.argv[4] || '{}';
const realFetch = globalThis.fetch;
const UA = 'Mozilla/5.0 (Linux; Android 17; 25102RK69C Build/CP2A.260605.016; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/159.0.8154.58 Mobile Safari/537.36 leadeon/12.0.5/CMCCIT';
const REF = 'https://dev.coc.10086.cn/coc/web6/dailyLoginEvent/index?pageId=2090341662452445184&channelId=P00000121418';
const GDT = 'https://dev.coc.10086.cn/coc/wasmrc/gDT';
const DIR = path.dirname(new URL(import.meta.url).pathname);

// ---- 浏览器环境桩 ----
const noop = () => {};
const stubCtx = new Proxy({}, {get: (t,p) => {
  if (p === 'getParameter') return () => 0;
  if (p === 'getShaderPrecisionFormat') return () => ({rangeMin:1, rangeMax:2, precision:3});
  if (p === 'getExtension') return () => null;
  if (p === 'getSupportedExtensions') return () => [];
  if (p === 'measureText') return () => ({width: 10});
  return () => undefined;
}});
const canvasStub = () => ({width:300, height:150, getContext: () => stubCtx, toDataURL: () => 'data:image/png;base64,AAAA', style:{}});
globalThis.document = {
  cookie: '', createElement: (t) => t === 'canvas' ? canvasStub() : {style:{}, setAttribute:noop},
  querySelector: () => null, getElementById: () => null,
  documentElement: {clientWidth:390, clientHeight:844}, body: {clientWidth:390, clientHeight:844},
  addEventListener: (t) => { console.error('[doc.addEventListener]', t); },
  removeEventListener: noop, visibilityState: 'visible', hidden: false, title: '7日打卡分百万',
  URL: REF, referrer: '', readyState: 'complete', documentURI: REF, characterSet: 'UTF-8',
  referrerPolicy: '', compatMode: 'CSS1Compat', designMode: 'off', dir: 'ltr',
};
const HIDE = new Set(['process','Bun','Deno','require','module','exports','__dirname','__filename','global','Buffer']);
globalThis.window = new Proxy(globalThis, {get(t,p){ if (typeof p === 'string' && HIDE.has(p)) return undefined; return t[p]; }});
globalThis.location = {href: REF, hostname:'dev.coc.10086.cn', protocol:'https:', search:'?pageId=2090341662452445184&channelId=P00000121418', pathname:'/coc/web6/dailyLoginEvent/index'};
globalThis.localStorage = {getItem: (k) => { console.error('[ls.getItem]', k); return null; }, setItem: noop, removeItem: noop, clear: noop, key: () => null, length: 0};
globalThis.screen = {width:393, height:873, colorDepth:24, pixelDepth:24};
Object.defineProperty(globalThis, 'navigator', {configurable:true, value: {userAgent: UA, language:'zh-CN', languages:['zh-CN','en'], platform:'Linux armv8l', hardwareConcurrency:8, onLine:true}});
globalThis.innerWidth = 393; globalThis.innerHeight = 873; globalThis.devicePixelRatio = 2.75;


const realFetch2 = realFetch.bind(globalThis);
// wasm 内部 gDT 请求：原样透传但补 Cookie/UA/Referer
globalThis.fetch = async (input, init) => {
  if (input instanceof Request) {
    const body = await input.clone().text();
    const headers = {'cookie': COOKIE, 'user-agent': UA, 'origin': 'https://dev.coc.10086.cn',
      'referer': REF, 'accept': '*/*'};
    for (const [k,v] of input.headers) headers[k] = v;
    const resp = await realFetch2(input.url, {method: input.method, headers, body});
    console.error('[gdt]', resp.status, (await resp.clone().text()).slice(0,120));
    return resp;
  }
  return realFetch2(input, init);
};
globalThis.Window = class Window {};
Object.setPrototypeOf(globalThis, globalThis.Window.prototype);
const {Wheel, initSync} = await import('./wheel.js');
initSync({module: fs.readFileSync(path.join(DIR, 'wheel_bg.wasm'))});
const w = Wheel.create_wheel();
const token = await w.g_dt_with_custom_url(GDT);
console.error('[gdt token]', token);
const out = w.roto(PAYLOAD);
const url = 'https://dev.coc.10086.cn' + API;
const body = JSON.stringify({cocEnContent: out[1]});
const resp = await realFetch2(url, {method: 'POST', headers: {
  'cookie': COOKIE, 'user-agent': UA, 'content-type': 'application/json', 'accept': 'application/json, text/plain, */*',
  'coc-aurora': out[0], 'coc-en-version': '1586234121417629696', 'origin': 'https://dev.coc.10086.cn',
  'referer': REF, 'x-requested-with': 'com.cqmc.client',
  'sec-ch-ua-platform': '"Android"', 'sec-ch-ua-mobile': '?1',
  'sec-ch-ua': '"Android WebView";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
  'accept-language': 'zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7',
}, body});
console.log(resp.status, (await resp.text()).slice(0, 600));
