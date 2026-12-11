// The stand's web page, served by the ESP32 at "/". It asks /state every 2 s and /history once.
#pragma once

static const char PAGE[] PROGMEM = R"HTML(<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Стенд умного дома</title>
<style>
:root{--bg:#f4f1ea;--card:#fffdf8;--ink:#23201b;--mute:#7a7266;--line:#e2dccf;--acc:#2f7d6d;--warn:#c0592b;--blue:#2f6fb0}
*{box-sizing:border-box}body{margin:0;font:16px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}
main{max-width:760px;margin:0 auto;padding:20px 16px 40px}
h1{font-size:22px;margin:0 0 4px}.sub{color:var(--mute);font-size:14px;margin-bottom:18px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--mute);margin-right:6px}
.dot.ok{background:var(--acc)}.dot.bad{background:var(--warn)}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}
.label{color:var(--mute);font-size:13px;text-transform:uppercase;letter-spacing:.04em}
.big{font-size:52px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.1;margin:6px 0 2px}
.big small{font-size:22px;color:var(--mute);font-weight:500}
.hint{font-size:14px;color:var(--mute)}.hint.warn{color:var(--warn)}
.bar{height:8px;border-radius:4px;background:#ebe5d8;margin-top:10px;position:relative;overflow:hidden}
.bar i{position:absolute;left:0;top:0;bottom:0;background:var(--blue);border-radius:4px;transition:width .6s}
.bar b{position:absolute;top:0;bottom:0;left:30%;width:30%;background:rgba(47,125,109,.18)}
.wide{grid-column:1/-1}canvas{width:100%;height:150px;display:block;margin-top:8px}
.relays{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-top:10px}
button.r{border:1px solid var(--line);background:#f7f3ea;border-radius:12px;padding:14px 6px;font:inherit;cursor:pointer;color:var(--ink)}
button.r .n{font-size:13px;color:var(--mute)}button.r .s{font-weight:650;margin-top:2px}
button.r.on{background:var(--acc);border-color:var(--acc);color:#fff}button.r.on .n{color:#d8efe9}
button.r:disabled{opacity:.6;cursor:wait}
.foot{color:var(--mute);font-size:13px;margin-top:16px}
@media(max-width:520px){.grid{grid-template-columns:1fr}.relays{grid-template-columns:1fr 1fr}.big{font-size:44px}}
</style></head><body><main>
<h1>Стенд умного дома</h1>
<div class="sub"><span class="dot" id="dot"></span><span id="status">подключаюсь…</span></div>
<div class="grid">
 <div class="card"><div class="label">Влажность</div>
  <div class="big"><span id="hum">—</span><small> %</small></div>
  <div class="hint" id="humHint">&nbsp;</div>
  <div class="bar"><b></b><i id="humBar" style="width:0"></i></div></div>
 <div class="card"><div class="label">Температура</div>
  <div class="big"><span id="temp">—</span><small> °C</small></div>
  <div class="hint" id="tempHint">&nbsp;</div></div>
 <div class="card wide"><div class="label">Влажность за последний час</div>
  <canvas id="chart" width="700" height="150"></canvas></div>
 <div class="card wide"><div class="label">Реле</div>
  <div class="relays" id="relays"></div></div>
</div>
<div class="foot" id="foot"></div>
</main><script>
const NAMES=["Реле 1","Реле 2","Реле 3","Реле 4"];
let hist=[],step=30,lastAdd=0,ch=[0,0,0,0],busy=false;
const $=id=>document.getElementById(id);
function humHint(h){if(h<30)return["Сухо: ниже нормы (30–60 %)",1];if(h>60)return["Влажно: выше нормы (30–60 %)",1];return["Норма (30–60 %)",0]}
function tempHint(t){if(t<18)return["Прохладно",1];if(t>27)return["Жарко",1];return["Комфортно",0]}
function relays(){const box=$("relays");if(!box.children.length){NAMES.forEach((n,i)=>{const b=document.createElement("button");b.className="r";b.onclick=()=>toggle(i);b.innerHTML='<div class="n">'+n+'</div><div class="s"></div>';box.appendChild(b)})}
 [...box.children].forEach((b,i)=>{b.classList.toggle("on",!!ch[i]);b.querySelector(".s").textContent=ch[i]?"вкл":"выкл";b.disabled=busy})}
async function toggle(i){busy=true;relays();try{const r=await fetch("/set?ch="+(i+1)+"&on="+(ch[i]?0:1),{method:"POST",headers:{"X-Token":localStorage.standToken||""}});
 if(r.status==401){const t=prompt("Пароль стенда");if(t){localStorage.standToken=t}}else if(r.ok){show(await r.json())}}catch(e){}busy=false;relays()}
function draw(){const c=$("chart"),x=c.getContext("2d"),W=c.width,H=c.height;x.clearRect(0,0,W,H);
 const v=hist.filter(a=>a!=null);x.font="12px system-ui";x.fillStyle="#7a7266";
 if(v.length<2){x.fillText("график появится через минуту",8,H/2);return}
 let lo=Math.min(...v,30)-5,hi=Math.max(...v,60)+5;const y=h=>H-8-(h-lo)/(hi-lo)*(H-16),X=i=>i/(hist.length-1)*(W-40)+32;
 x.fillStyle="rgba(47,125,109,.10)";x.fillRect(32,y(60),W-40,y(30)-y(60));
 [lo+5,30,60,hi-5].forEach(g=>{x.fillStyle="#7a7266";x.fillText(Math.round(g),4,y(g)+4)});
 x.strokeStyle="#2f6fb0";x.lineWidth=2.5;x.beginPath();let s=false;hist.forEach((h,i)=>{if(h==null){s=false;return}s?x.lineTo(X(i),y(h)):x.moveTo(X(i),y(h));s=true});x.stroke()}
function show(d){ch=d.ch||ch;const ok=d.sensor_ok;
 $("hum").textContent=ok?Math.round(d.hum):"—";$("temp").textContent=ok?d.temp.toFixed(1):"—";
 if(ok){const[h,hw]=humHint(d.hum),[t,tw]=tempHint(d.temp);$("humHint").textContent=h;$("humHint").className="hint"+(hw?" warn":"");
  $("tempHint").textContent=t;$("tempHint").className="hint"+(tw?" warn":"");$("humBar").style.width=Math.min(100,d.hum)+"%"}
 else{$("humHint").textContent="датчик не отвечает: проверьте провода";$("humHint").className="hint warn";$("tempHint").textContent=" "}
 $("dot").className="dot "+(ok?"ok":"bad");$("status").textContent=ok?"на связи, датчик работает":"плата на связи, датчик молчит";
 if(d.mode=="simulator"){$("status").textContent="симулятор: плата ещё не подключена, значения придуманы";$("dot").className="dot"}
 $("foot").textContent="Адрес: "+d.ip+(d.rssi?" · Wi-Fi "+d.rssi+" дБм":"")+" · работает "+Math.floor(d.uptime_s/60)+" мин";
 if(ok&&Date.now()-lastAdd>step*1000){hist.push(d.hum);if(hist.length>120)hist.shift();lastAdd=Date.now();draw()}
 relays()}
async function poll(){try{const r=await fetch("/state",{cache:"no-store"});show(await r.json())}
 catch(e){$("dot").className="dot bad";$("status").textContent="нет связи с платой"}setTimeout(poll,2000)}
async function loadHist(){try{const r=await fetch("/history");const d=await r.json();hist=d.hum;step=d.step_s;lastAdd=Date.now()}catch(e){}draw()}
relays();loadHist().then(poll);
</script></body></html>)HTML";
