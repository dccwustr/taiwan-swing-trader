# -*- coding: utf-8 -*-
"""賽博龐克外觀（Derek 2026-12-27）。只有樣式，疊在原本的 CSS 後面；拿掉這個檔就回到舊外觀。
台股慣例不變：紅漲綠跌。青色＝框線與選取，黃色＝現在要做的事，洋紅只做裝飾。"""

CYBER = """<style>
@import url('https://fonts.googleapis.com/css2?family=Chakra+Petch:wght@500;600;700&family=Noto+Sans+TC:wght@400;500;700;900&display=swap');
:root{--c:#19e3ff;--m:#ff2bd6;--y:#fcee0a;--up:#ff5470;--dn:#2bf5a0;--tx:#e4f6ff;--mu:#8fb0c6;--bg:#05060f;--pn:#0a1020;--ln:#17405a;--f:'Chakra Petch','Noto Sans TC','PingFang TC',sans-serif}
.stApp{background-color:var(--bg);background-image:linear-gradient(rgba(25,227,255,.05) 1px,transparent 1px),linear-gradient(90deg,rgba(25,227,255,.05) 1px,transparent 1px),radial-gradient(900px 480px at 12% -8%,rgba(255,43,214,.20),transparent 70%),radial-gradient(900px 520px at 95% 4%,rgba(25,227,255,.16),transparent 70%);background-size:36px 36px,36px 36px,auto,auto}
.stApp::after{content:"";position:fixed;inset:0;pointer-events:none;z-index:0;background:repeating-linear-gradient(0deg,rgba(0,0,0,.16) 0 1px,transparent 1px 3px)}
.dt,.stApp p,.stApp button,.stApp label,.stApp summary{font-family:var(--f)}
.dt{color:var(--tx)}
.dt .ttl{font-family:var(--f);font-size:34px;font-weight:900;letter-spacing:.08em;color:#fff;text-shadow:-2px 0 rgba(255,43,214,.85),2px 0 rgba(25,227,255,.85),0 0 24px rgba(25,227,255,.45);padding-bottom:12px}
.dt .ttl::after{content:"";display:block;height:3px;margin-top:12px;background:linear-gradient(90deg,var(--y) 0 56px,transparent 56px 62px,var(--c) 62px 130px,transparent 130px 136px,var(--m) 136px 160px,rgba(25,227,255,.25) 160px,transparent)}
.dt .sub,.dt .note,.dt .ln.sub,.dt .bar,.dt th,.dt .three span,.dt .kpi span,.dt .steps{color:var(--mu)}
.dt .up,.dt .bar b.up{color:var(--up)}.dt .dn{color:var(--dn)}.dt .warn,.dt .bar b.warn{color:var(--y)}
.dt .ln,.dt .g,.dt table.wl td.note{color:#bcd6e6}
.dt .bar{border-bottom:1px solid var(--ln)}.dt .bar b{color:#fff}
.dt .bar b::before{content:"";display:inline-block;width:8px;height:14px;margin-right:9px;background:currentColor;transform:skewX(-18deg);box-shadow:0 0 10px currentColor;vertical-align:-1px}
/* 切角面板：外層是線，::before 是面 */
.dt .card,.dt .al{--e:var(--ln);--cut:18px;position:relative;isolation:isolate;border:0;border-radius:0;background:var(--e);clip-path:polygon(var(--cut) 0,100% 0,100% calc(100% - var(--cut)),calc(100% - var(--cut)) 100%,0 100%,0 var(--cut))}
.dt .card::before,.dt .al::before{content:"";position:absolute;inset:1px;z-index:-1;background:linear-gradient(160deg,#0d1a30,var(--pn) 45%,#080c18);clip-path:polygon(calc(var(--cut) - .4px) 0,100% 0,100% calc(100% - var(--cut) + .4px),calc(100% - var(--cut) + .4px) 100%,0 100%,0 calc(var(--cut) - .4px))}
.dt .card::after{content:"";position:absolute;top:0;right:0;width:84px;height:3px;background:var(--c);box-shadow:0 0 12px var(--c)}
.dt .card{--e:linear-gradient(135deg,var(--c),var(--ln) 32%,var(--ln) 70%,var(--m))}
.dt .card.on{--e:var(--y)}.dt .card.on::after{background:var(--y);box-shadow:0 0 14px var(--y)}
.dt .card.on::before{background:linear-gradient(160deg,#26240a,var(--pn) 55%)}
.dt .al{--e:var(--y)}.dt .al.red{--e:var(--up)}
.dt .al::before{background:repeating-linear-gradient(-45deg,rgba(252,238,10,.07) 0 10px,transparent 10px 20px),#12120c}
.dt .al.red::before{background:repeating-linear-gradient(-45deg,rgba(255,84,112,.09) 0 10px,transparent 10px 20px),#170a14}
.dt .al h3{color:var(--y);letter-spacing:.06em}.dt .al.red h3{color:var(--up);text-shadow:0 0 14px rgba(255,84,112,.6)}
.dt .flag.red{color:var(--up)}.dt .flag.yel{color:var(--y)}
.dt .nm{color:#fff;font-weight:900;letter-spacing:.02em}.dt .nm .sub{color:var(--c);font-size:15px;font-weight:600;margin-left:4px}
.dt .px{font-size:22px}
.dt .act{color:var(--y);text-shadow:0 0 18px rgba(252,238,10,.35)}
.dt .act.buy{display:table;color:#0a0a05;background:var(--y);padding:4px 18px 4px 14px;text-shadow:none;clip-path:polygon(0 0,100% 0,calc(100% - 12px) 100%,0 100%)}
.dt .act.hold{color:#fff;text-shadow:none}
.dt .three{border-color:var(--ln);background:rgba(25,227,255,.045)}.dt .three div{padding:12px 14px}.dt .three div+div{padding-left:14px;border-left-color:var(--ln)}
.dt .three b{font-size:28px;line-height:1.25;color:#fff}.dt .three b.up{color:var(--up);text-shadow:0 0 16px rgba(255,84,112,.45)}.dt .three b.dn{color:var(--dn);text-shadow:0 0 16px rgba(43,245,160,.4)}
.dt h3{color:var(--c);letter-spacing:.04em}
.dt th{border-bottom-color:var(--c)}.dt td{border-bottom-color:#10263a}.dt tr:hover td{background:rgba(25,227,255,.06)}
.dt .kpi>div{padding:10px 14px;background:rgba(25,227,255,.06);border-left:3px solid var(--c)}
/* 按鈕、開關、收合 */
[data-testid="stButtonGroup"] button{border-radius:0!important;border:1px solid var(--ln)!important;background:rgba(10,16,32,.85)!important;color:var(--tx)!important;transition:color .18s,border-color .18s,box-shadow .18s}
[data-testid="stButtonGroup"] button:hover{border-color:var(--c)!important;color:#fff!important;box-shadow:inset 0 0 16px rgba(25,227,255,.25)}
[data-testid="stButtonGroup"] button[data-testid$="Active"],[data-testid="stButtonGroup"] button[aria-checked="true"]{background:var(--c)!important;border-color:var(--c)!important;color:#04121a!important;box-shadow:0 0 20px rgba(25,227,255,.45)}
[data-testid="stButtonGroup"] button[data-testid$="Active"] p,[data-testid="stButtonGroup"] button[aria-checked="true"] p{color:#04121a!important;font-weight:700}
.stApp button:focus-visible,.stApp summary:focus-visible{outline:2px solid var(--y)!important;outline-offset:3px}
[data-testid="stExpander"] details{border:1px solid var(--ln)!important;border-radius:0!important;background:rgba(10,16,32,.8)}
[data-testid="stExpander"] summary:hover{color:var(--c)}
[data-testid="stAlert"]>div{border-radius:0!important;border-left:3px solid var(--c)}
@media(max-width:640px){.dt .ttl{font-size:30px}.dt .card,.dt .al{--cut:14px}.dt .three div,.dt .three div+div{padding:10px 8px}.dt .three b{font-size:21px}.dt .three span{font-size:12px}.dt .act.buy{padding:4px 18px 4px 10px}[data-testid="stButtonGroup"] button{padding:0 14px}}
[data-testid="stAppViewContainer"]{position:relative;z-index:1;background:transparent!important}
@media(prefers-contrast:more){.stApp::after{display:none}}
</style>"""
