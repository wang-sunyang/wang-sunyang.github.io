/* lang_smoke.js — 27 语言运行时回读冒烟
 
  对每个页面加载一次 JSDOM，然后逐个语言注入官方 i18n 包并重渲染，
  断言：① 无未捕获异常 ② html lang/dir 正确 ③ 包内每个已声明的 data-i18n 键
  都真实落到 DOM ④ 无 U+FFFD 替换符。
 
  用法：NODE_PATH=<deps>/node_modules node tools/lang_smoke.js [--verbose]
*/
const fs = require('fs');
const path = require('path');
const { JSDOM, VirtualConsole } = require('jsdom');

const W = path.join(__dirname, '..');
const PAGES = [
  ['index', 'index.html'],
  ['blog', 'blog.html'],
  ['notfound', '404.html'],
  ['posts/handwritten-html', 'posts/handwritten-html.html'],
  ['posts/site-r6-optimization', 'posts/site-r6-optimization.html'],
  ['posts/three-habits', 'posts/three-habits.html'],
];
const LANGS = ['ar','bn','cs','de','el','es','fa','fr','he','hi','id','it','ja','ko','ms',
  'nl','pl','pt','ro','ru','sv','th','tl','tr','uk','ur','vi'];
const RTL = ['ar', 'fa', 'he', 'ur'];
const VERBOSE = process.argv.includes('--verbose');

let pass = 0, bad = 0;
const fails = [];
function chk(page, lang, name, ok, detail) {
  if (ok) { pass++; if (VERBOSE) console.log('PASS  ' + page + '/' + lang + ' ' + name); }
  else { bad++; fails.push(page + '/' + lang + ' ' + name + (detail ? '  ' + detail : '')); }
}

function readPkt(page, lang) {
  const src = fs.readFileSync(path.join(W, 'i18n', page, lang + '.js'), 'utf8');
  const i = src.indexOf('{', src.indexOf('__I18N_PUSH__('));
  // 用与运行时一致的宽松方式：截到最后一个 ");"
  const end = src.lastIndexOf('});');
  const json = src.slice(i, end + 1);
  return JSON.parse(json);
}

function getPath(obj, p) {
  return p.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);
}

function flatKeys(o, pre, out) {
  out = out || [];
  if (o && typeof o === 'object' && !Array.isArray(o)) {
    for (const k in o) flatKeys(o[k], pre ? pre + '.' + k : k, out);
  } else if (o !== undefined && o !== null && typeof o !== 'object') {
    out.push(pre);
  }
  return out;
}

for (const [page, file] of PAGES) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => {
    const m = String(e && e.message || e);
    if (/Could not load|Not implemented|resource|net::|css/i.test(m)) return; // 资源类忽略
    errors.push(m.slice(0, 160));
  });
  vc.on('error', (m) => errors.push('console.error: ' + String(m).slice(0, 160)));

  const html = fs.readFileSync(path.join(W, file), 'utf8');
  const dom = new JSDOM(html, {
    url: 'https://wang-sunyang.github.io/' + (file === 'index.html' ? '' : file),
    runScripts: 'dangerously',
    pretendToBeVisual: true,
    virtualConsole: vc,
    beforeParse(w) {
      w.HTMLCanvasElement.prototype.getContext = () => null;
      w.matchMedia = w.matchMedia || (() => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
    },
  });
  const w = dom.window, d = w.document;

  for (const lang of LANGS) {
    let pkt;
    try { pkt = readPkt(page, lang); }
    catch (e) { chk(page, lang, '包可解析', false, e.message.slice(0, 80)); continue; }

    errors.length = 0;
    try {
      if (typeof w.__I18N_PUSH__ === 'function') w.__I18N_PUSH__(lang, pkt);
      if (typeof w.__renderLang === 'function') w.__renderLang(lang);
      else if (typeof w.setLang === 'function') w.setLang(lang);
      else throw new Error('页面未暴露 __renderLang/setLang');
    } catch (e) {
      chk(page, lang, '注入渲染', false, e.message.slice(0, 80));
      continue;
    }

    chk(page, lang, '无未捕获异常', errors.length === 0, errors.slice(0, 2).join(' | '));

    const wantLang = /^(zh|en)/.test(lang) ? lang : lang;
    chk(page, lang, 'html lang', d.documentElement.getAttribute('lang') === wantLang,
      '实际 ' + d.documentElement.getAttribute('lang'));
    const wantDir = RTL.includes(lang) ? 'rtl' : 'ltr';
    chk(page, lang, 'html dir', (d.documentElement.getAttribute('dir') || 'ltr') === wantDir,
      '实际 ' + d.documentElement.getAttribute('dir'));

    // 包内声明的键，凡页面有对应 data-i18n 元素，文本必须一致
    const keys = new Set(flatKeys(pkt, '', []));
    let checked = 0, mismatch = [];
    d.querySelectorAll('[data-i18n]').forEach((el) => {
      const k = el.getAttribute('data-i18n');
      if (!keys.has(k)) return;
      const v = getPath(pkt, k);
      if (typeof v !== 'string' || /\{/.test(v)) return; // 占位符/富文本键跳过
      const got = (el.textContent || '').trim();
      checked++;
      if (got !== v.trim() && mismatch.length < 3) mismatch.push(k + ': ' + JSON.stringify(got.slice(0, 24)));
    });
    chk(page, lang, '包内键已渲染', mismatch.length === 0,
      '核验 ' + checked + ' 键' + (mismatch.length ? ' 不符 ' + mismatch.join('; ') : ''));

    const txt = d.body.textContent || '';
    chk(page, lang, '无 U+FFFD', txt.indexOf('\uFFFD') < 0, '');
  }
  dom.window.close();
}

console.log('\n合计通过 ' + pass + ' 条，失败 ' + bad + ' 条');
if (fails.length) {
  console.log('--- 失败明细（前 30）---');
  fails.slice(0, 30).forEach((f) => console.log('  ' + f));
}
process.exit(bad ? 1 : 0);
