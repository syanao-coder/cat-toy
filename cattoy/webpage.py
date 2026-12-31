"""スマホ用の操作画面（ホーム画面に追加するとアプリのように使える）。"""

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">
<rect width="96" height="96" rx="22" fill="#1f2937"/>
<path d="M22 70V34l12 10h28l12-10v36a8 8 0 0 1-8 8H30a8 8 0 0 1-8-8z" fill="#f9fafb"/>
<circle cx="38" cy="58" r="4" fill="#1f2937"/><circle cx="58" cy="58" r="4" fill="#1f2937"/>
<circle cx="76" cy="22" r="7" fill="#ef4444"/>
</svg>"""

MANIFEST = """{
  "name": "ねこレーザー",
  "short_name": "ねこレーザー",
  "start_url": "/",
  "display": "standalone",
  "background_color": "#111827",
  "theme_color": "#111827",
  "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]
}"""

CONTROL_PAGE = """<!doctype html>
<html lang="ja"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#111827">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="ねこレーザー">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" href="/icon.svg">
<title>ねこレーザー</title>
<style>
:root {
  --bg: #f3f4f6; --card: #ffffff; --text: #111827; --sub: #6b7280; --line: #e5e7eb;
  --on: #16a34a; --off: #9ca3af; --warn: #b45309; --warn-bg: #fef3c7; --bar: #60a5fa;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #0b1120; --card: #1f2937; --text: #f9fafb; --sub: #9ca3af; --line: #374151;
          --on: #22c55e; --off: #4b5563; --warn: #fcd34d; --warn-bg: #422006; --bar: #3b82f6; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
       font-family: system-ui, -apple-system, "Hiragino Sans", "Noto Sans JP", sans-serif;
       padding: max(16px, env(safe-area-inset-top)) 16px 32px; }
main { max-width: 480px; margin: 0 auto; display: grid; gap: 14px; }
h1 { font-size: 18px; margin: 4px 0 0; font-weight: 600; }
.card { background: var(--card); border-radius: 16px; padding: 16px; }
.hero { display: grid; justify-items: center; gap: 10px; padding: 24px 16px; }
#toggle { width: 148px; height: 148px; border-radius: 50%; border: none; cursor: pointer;
          font-size: 34px; font-weight: 700; color: #fff; background: var(--off);
          box-shadow: 0 6px 18px rgba(0,0,0,.18); transition: background .2s, transform .1s; }
#toggle.on { background: var(--on); }
.modes { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; width: 100%; max-width: 340px; margin-top: 6px; }
.modes .plain.on { background: var(--on); border-color: var(--on); color: #fff; font-weight: 700; }
#toggle:active { transform: scale(.96); }
#toggle:disabled { opacity: .6; }
#label { font-size: 20px; font-weight: 600; text-align: center; }
#sub { color: var(--sub); font-size: 14px; text-align: center; }
.warn { background: var(--warn-bg); color: var(--warn); border-radius: 12px; padding: 10px 12px;
        font-size: 14px; display: none; }
.row { display: flex; justify-content: space-between; padding: 7px 0; border-bottom: 1px solid var(--line);
       font-size: 15px; }
.row:last-child { border-bottom: none; }
.row span:first-child { color: var(--sub); }
.big { font-size: 28px; font-weight: 700; }
.bars { display: grid; grid-template-columns: repeat(7, 1fr); gap: 6px; align-items: end; height: 70px;
        margin-top: 10px; }
.bar { background: var(--bar); border-radius: 4px 4px 0 0; min-height: 2px; }
.days { display: grid; grid-template-columns: repeat(7, 1fr); gap: 6px; font-size: 11px; color: var(--sub);
        text-align: center; margin-top: 4px; }
button.plain:disabled { opacity: .45; }
button.plain { width: 100%; padding: 12px; border-radius: 12px; border: 1px solid var(--line);
               background: transparent; color: var(--text); font-size: 15px; cursor: pointer; }
#live img { width: 100%; border-radius: 10px; display: block; cursor: crosshair; }
#stage { position: relative; margin-top: 10px; user-select: none; -webkit-user-select: none; }
#zones { position: absolute; inset: 0; pointer-events: none; }
#stage.editing #zones { pointer-events: auto; touch-action: none; }
.zone { position: absolute; border: 2px solid #ef4444; background: rgba(239, 68, 68, .22); border-radius: 4px; }
.zone .lbl { position: absolute; left: 0; top: 0; background: #ef4444; color: #fff; font-size: 11px; padding: 0 4px;
             border-radius: 0 0 4px 0; white-space: nowrap; }
#stage.editing .zone { cursor: move; }
.zone.sel { border-color: #f59e0b; background: rgba(245, 158, 11, .28); }
.zone.sel .lbl { background: #f59e0b; left: 12px; }
.handle { position: absolute; width: 22px; height: 22px; margin: -11px 0 0 -11px; border-radius: 50%;
          background: #fff; border: 2px solid #f59e0b; box-shadow: 0 1px 4px rgba(0,0,0,.3); }
.handle.nw { left: 0; top: 0; cursor: nwse-resize; } .handle.ne { left: 100%; top: 0; cursor: nesw-resize; }
.handle.sw { left: 0; top: 100%; cursor: nesw-resize; } .handle.se { left: 100%; top: 100%; cursor: nwse-resize; }
#areaSvg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
#areaSvg * { vector-effect: non-scaling-stroke; }
#areaSvg .reach { fill: none; stroke: #fff; stroke-width: 2; stroke-dasharray: 5 5; }
#areaSvg .shape { fill: rgba(34, 197, 94, .25); stroke: #22c55e; stroke-width: 3; stroke-linejoin: round; }
#areaSvg .shape.open { fill: none; }
#areaSvg .shape.bad { stroke: #ef4444; fill: rgba(239, 68, 68, .2); }
#areaHow { min-height: 6.4em; }  /* 文の長さが変わっても、下のボタンの位置をずらさない（押し間違いを防ぐ） */
#areaPts { position: absolute; inset: 0; display: none; touch-action: none; cursor: crosshair; }
#stage.drawing #areaPts { display: block; }
#stage.drawing { margin-bottom: 30px; }  /* 下端のつまみが、説明の文に重ならないように */
#stage.drawing #zones { opacity: .5; }
.pt { position: absolute; width: 18px; height: 18px; margin: -9px 0 0 -9px; border-radius: 50%; background: #fff;
      border: 3px solid #22c55e; box-shadow: 0 1px 4px rgba(0,0,0,.4); cursor: move; }
.pt::after { content: ''; position: absolute; inset: -12px; border-radius: 50%; }
.pt.first { border-color: #0ea5e9; }
.corner { position: absolute; width: 18px; height: 18px; margin: -9px 0 0 -9px; background: #22c55e; border: 2px solid #fff;
          border-radius: 4px; box-shadow: 0 1px 4px rgba(0,0,0,.5); cursor: nwse-resize; }
.corner::after { content: ''; position: absolute; inset: -11px; }
.corner.ne, .corner.sw { cursor: nesw-resize; }
#areaSvg .frame { fill: none; stroke: #22c55e; stroke-width: 1; stroke-dasharray: 2 4; }
.pt.sel { background: #f59e0b; }
.tools { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
.field { align-items: center; }
.field input { font: inherit; color: var(--text); background: var(--bg); border: 1px solid var(--line); border-radius: 8px;
               padding: 7px 8px; }
.field input[type=number] { width: 72px; text-align: right; }
.field input:disabled { opacity: .4; }
.win { border-bottom: 1px solid var(--line); padding: 10px 0; }
.win .days { grid-template-columns: repeat(7, 1fr); margin: 0 0 8px; }
.chip { border: 1px solid var(--line); border-radius: 8px; background: transparent; color: var(--sub); font-size: 14px; padding: 8px 0; cursor: pointer; }
.chip.on { background: var(--on); border-color: var(--on); color: #fff; font-weight: 700; }
.small { border: 1px solid var(--line); border-radius: 8px; background: transparent; color: var(--text); font-size: 14px; padding: 7px 12px; cursor: pointer;
         white-space: nowrap; flex: none; }
.field select { font: inherit; color: var(--text); background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: 7px 8px; }
.timer { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 0; font-size: 15px; }
.hint { font-size: 13px; color: var(--sub); margin: 8px 0 0; }
pre { background: var(--bg); padding: 8px; border-radius: 8px; white-space: pre-wrap; word-break: break-all;
      font-size: 12px; }
details summary { cursor: pointer; color: var(--sub); font-size: 14px; margin-top: 10px; }
</style></head>
<body><main>
<h1>ねこレーザー</h1>

<div id="offline" class="warn"></div>
<div id="rebooted" class="warn"></div>
<div id="needcal" class="warn">まだ位置合わせをしていません。「ライブ映像を見る」→「遊ぶ範囲を変える」で、遊ばせたい所を囲んで保存してください。</div>

<section class="card hero">
  <button id="toggle" disabled>…</button>
  <div id="label">接続中…</div>
  <div id="sub"></div>
  <div class="modes">
    <button class="plain" id="modeCat">猫に合わせる</button>
    <button class="plain" id="modeAlways">光りっぱなし</button>
  </div>
  <div id="modeHint" class="hint" style="margin:0"></div>
  <div style="display:grid;gap:8px;font-size:15px">
    <label id="lureRow"><input type="checkbox" id="idleLure"> 猫がいない間も、光って誘う</label>
    <label id="styleRow" class="field" style="margin-left:24px" hidden>動き <select id="lureStyle"><option value="sway">1 か所でゆらゆら</option><option value="roam">広く動き回る</option></select></label>
    <label id="personRow"><input type="checkbox" id="personOff"> 人が写っている間は消す</label>
    <label id="darkRow"><input type="checkbox" id="darkOff"> 部屋が暗すぎて見えない間は消す</label>
    <label id="hoursRow"><input type="checkbox" id="hoursOff"> 時間帯の外では止める<span id="hoursText"></span></label>
  </div>
</section>

<section class="card">
  <div style="color:var(--sub);font-size:14px">タイマー</div>
  <div id="timers"></div>
  <div class="row field" style="border:none"><span>いつ</span><span>
    <select id="tmWhen">
      <option value="15">15 分後</option><option value="30" selected>30 分後</option><option value="60">1 時間後</option>
      <option value="120">2 時間後</option><option value="180">3 時間後</option>
      <option value="min">分で決める</option><option value="at">時刻で決める</option>
    </select>
    <span id="tmMinBox" hidden><input type="number" id="tmMin" min="1" max="1440" step="1" value="45" inputmode="numeric"> 分後</span>
    <input type="time" id="tmAt" value="21:00" hidden></span></div>
  <div class="tools" style="margin-top:0">
    <button class="plain" id="tmStop">タイマーで止める</button>
    <button class="plain" id="tmStart">タイマーで始める</button>
  </div>
  <p class="hint" id="tmHint"></p>
</section>

<section class="card">
  <div style="color:var(--sub);font-size:14px">今日遊んだ時間</div>
  <div class="big" id="today">–</div>
  <div class="bars" id="bars"></div>
  <div class="days" id="days"></div>
</section>

<section class="card">
  <details id="playBox">
    <summary style="margin-top:0">スケジュール・間欠運転・休憩</summary>
    <label style="display:block;margin:12px 0 4px;font-size:15px"><input type="checkbox" id="allDay"> いつでも動かす（時間帯の外でも止めない）</label>
    <div id="wins"></div>
    <button class="plain" id="winAdd" style="margin-top:8px">＋ 時間帯を追加</button>
    <label style="display:block;margin:18px 0 4px;font-size:15px"><input type="checkbox" id="intv"> 間欠運転（動かす・休むをくり返す）</label>
    <div class="row field"><span>動かす</span><span><input type="number" id="onMin" min="1" max="720" step="1" inputmode="numeric"> 分</span></div>
    <div class="row field" style="margin-bottom:14px"><span>休む</span><span><input type="number" id="offMin" min="1" max="720" step="1" inputmode="numeric"> 分</span></div>
    <div class="row field"><span>猫と遊ぶ 1 回の長さ</span><span><input type="number" id="sessMin" min="1" max="60" step="1" inputmode="numeric"> 分まで</span></div>
    <div class="row field"><span>遊んだ後の休憩（0 = なし）</span><span><input type="number" id="coolMin" min="0" max="720" step="1" inputmode="numeric"> 分</span></div>
    <p class="hint" id="playHint"></p>
    <button class="plain" id="playSave" style="margin-top:8px">保存する</button>
    <div id="playMsg" class="hint"></div>
  </details>
</section>

<section class="card" id="live">
  <button class="plain" id="liveBtn">ライブ映像を見る</button>
  <div id="liveBox" hidden>
    <div id="stage"><img id="liveImg" alt="カメラ映像"><div id="zones"></div>
      <svg id="areaSvg" viewBox="0 0 1 1" preserveAspectRatio="none"></svg><div id="areaPts"></div></div>
    <p class="hint" id="liveLegend"></p>
    <button class="plain" id="areaEdit" style="margin-top:8px">遊ぶ範囲を変える</button>
    <div id="areaTools" hidden>
      <p class="hint" id="areaHow"></p>
      <div class="tools">
        <button class="plain" id="areaUndo">1 つ戻す</button>
        <button class="plain" id="areaDel">選んだ点を消す</button>
        <button class="plain" id="areaNew">最初から囲む</button>
        <button class="plain" id="areaAuto">自動に戻す</button>
        <button class="plain" id="areaSave">保存する</button>
        <button class="plain" id="areaCancel">やめる</button>
      </div>
    </div>
    <div id="areaMsg" class="hint"></div>
    <button class="plain" id="areaGrow" style="margin-top:8px" hidden>囲んだ所まで届くように測る</button>
    <button class="plain" id="areaStop" style="margin-top:8px" hidden>測るのを中止</button>
    <button class="plain" id="zoneEdit" style="margin-top:8px">禁止エリアを設定する</button>
    <div id="zoneTools" hidden>
      <p class="hint">赤い枠の中（と少し外側）には、遊んでいる間レーザーを当てません。窓・テレビ・鏡・ソファの上などを囲ってください。
        枠はドラッグで動かし、角の ● で大きさを変えます。</p>
      <div class="tools">
        <button class="plain" id="zoneAdd">＋ 枠を追加</button>
        <button class="plain" id="zoneDel" disabled>選んだ枠を消す</button>
        <button class="plain" id="zoneSave">保存する</button>
        <button class="plain" id="zoneCancel">やめる</button>
      </div>
    </div>
    <div id="zoneMsg" class="hint"></div>
    <details>
      <summary>座標を調べる（映像をタップして記録。finish_point の設定用）</summary>
      <button class="plain" id="clearPts" style="margin-top:8px">記録をクリア</button>
      <pre id="pts">（まだ記録していません）</pre>
    </details>
  </div>
</section>

<section class="card" id="detail"></section>

<section class="card" id="adjust">
  <details id="adjustBox">
    <summary style="margin-top:0">調整（設置したとき・取り付けを動かしたとき）</summary>
    <p style="font-size:14px;color:var(--sub)">組み立て: サーボの羽根や首を付けるとき、両方のサーボを真ん中（90°）に向けて 10 分間止めておきます。
      <b>初めて押すときはサーボが勢いよく動く</b>ことがあるので、指を離しておいてください。</p>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
      <button class="plain" id="centerBtn">90° に合わせる</button>
      <button class="plain" id="centerStop">力を抜く</button>
    </div>
    <div id="centerMsg" style="font-size:14px;margin:8px 0"></div>
    <hr style="border:none;border-top:1px solid var(--line);margin:16px 0">
    <p style="font-size:14px;color:var(--sub)"><b>レーザーが動く範囲</b>は、上の「ライブ映像」の「遊ぶ範囲を変える」で、映像の上で囲んで決めます。
      サーボの角度は自動で決まります。</p>
    <p style="font-size:14px;color:var(--sub)">台やカメラの向きが変わったときは、囲み直してから、位置合わせをやり直してください。レーザーを点滅させて、
      映像とサーボの角度を対応付けます（約 3〜6 分）。<b>囲んだ所の近くに、猫と人がいない状態で</b>行ってください（いる間は、消灯して待ちます）。</p>
    <button class="plain" id="calBtn">位置合わせをやり直す</button>
    <button class="plain" id="calCancel" style="margin-top:8px" hidden>位置合わせを中止</button>
    <div id="calMsg" style="font-size:14px;margin:8px 0;white-space:pre-wrap"></div>
    <a id="calImg" href="/calibration.jpg" target="_blank" style="font-size:14px" hidden>結果の画像を見る</a>
    <details id="manualBox" style="margin-top:12px">
      <summary>手動で向ける（組み立ての確認・うまくいかないとき）</summary>
      <p style="font-size:14px;color:var(--sub)">レーザーが点くか、サーボが動くかを確かめます。人や猫の目に向けないでください。</p>
      <div class="row"><span>パン（左右）</span><span id="panVal">–</span></div>
      <input type="range" id="pan" min="0" max="180" step="1" style="width:100%">
      <div class="row"><span>チルト（上下）</span><span id="tiltVal">–</span></div>
      <input type="range" id="tilt" min="0" max="180" step="1" style="width:100%">
      <label style="display:block;margin:10px 0;font-size:15px"><input type="checkbox" id="aimLaser"> レーザーを点ける</label>
      <button class="plain" id="stopAim">終える（レーザーを消す）</button>
      <div id="limitMsg" style="font-size:14px;margin:8px 0"></div>
      <pre id="limits"></pre>
    </details>
  </details>
</section>

<section class="card" id="maint" hidden>
  <details>
    <summary style="margin-top:0">メンテナンス（ESP32）</summary>
    <div id="fwInfo" style="font-size:14px;margin:10px 0"></div>
    <div id="rebootLog" style="font-size:14px;margin:10px 0;white-space:pre-wrap"></div>
    <button class="plain" id="findBtn">ESP32 を探す（IP アドレスが変わったとき）</button>
    <div id="findMsg" style="font-size:14px;margin:8px 0"></div>
    <div id="motionBox" hidden style="margin:12px 0">
      <div style="font-size:14px;color:var(--sub)">サーボの動き（遅いほど静かで、電気の負担も小さくなります）</div>
      <select id="motion" style="width:100%;padding:10px;margin-top:6px;font-size:15px;border-radius:10px">
        <option value="4000,60000">標準（毎秒 360°）</option>
        <option value="2600,30000">おだやか（毎秒 230°）</option>
        <option value="1600,15000">静か（毎秒 140°。逃げる動きも遅くなる）</option>
      </select>
      <div id="motionMsg" style="font-size:14px;margin:8px 0"></div>
    </div>
    <div style="font-size:14px;color:var(--sub)">新しいファームウェア（cattoy_esp32.ino.bin）</div>
    <input type="file" id="fwFile" accept=".bin" style="margin:8px 0;width:100%">
    <button class="plain" id="fwBtn">ファームウェアを書き換える</button>
    <div id="fwMsg" style="font-size:14px;margin:8px 0;white-space:pre-wrap"></div>
    <button class="plain" id="rebootBtn">ESP32 を再起動</button>
  </details>
</section>
<div id="appVer" style="text-align:center;font-size:12px;color:var(--sub)"></div>
</main>
<script>
const $ = id => document.getElementById(id);
let st = null, timer = null, busy = false, pts = [];

function fmtMin(s) { return s < 60 ? Math.round(s) + ' 秒' : Math.round(s / 60) + ' 分'; }
function fmtSpan(s) { return s >= 86400 ? Math.floor(s / 86400) + ' 日' : s >= 3600 ? Math.floor(s / 3600) + ' 時間' : fmtMin(s); }

function render() {
  if (!st) return;
  const t = $('toggle');
  t.disabled = busy;
  t.textContent = st.enabled ? 'ON' : 'OFF';
  t.classList.toggle('on', st.enabled);
  $('label').textContent = st.label;
  const sub = [];
  if (st.enabled && st.mode === 'play') sub.push('今回 ' + fmtMin(st.session_played_s) + (st.takes_breaks ? ' / ' + fmtMin(st.session_max_s) : ''));
  if (st.interval.moving) sub.push('間欠運転（あと ' + fmtMin(st.interval.left_s) + 'で休み）');
  const n = st.schedule.length;
  const hours = n > 1 ? 'スケジュール ' + n + ' 件' : st.active_hours;
  if (n) sub.push(!st.hours_on ? '時間帯の外でも動きます' : n > 1 ? hours : '動作時間 ' + hours);
  if (st.enabled && st.person && st.person_safety && !st.always_on) sub.push('人が写っているので、消して待っています');
  if (st.enabled && st.too_dark && !st.dark_safety && !st.always_on && st.vision !== 'off') sub.push('暗すぎて、猫も人も見えていません');
  $('sub').textContent = sub.join('　');
  $('modeCat').classList.toggle('on', !st.always_on); $('modeAlways').classList.toggle('on', !!st.always_on);
  $('modeHint').textContent = st.always_on
    ? '人や猫がいても消えません。遊ぶ範囲の中を、禁止エリアをよけて動き続けます。人の顔が入る所は、遊ぶ範囲から外してください。'
    : (st.idle_lure ? '猫がいない間も光って動き、猫が来たらそのまま遊びます。' : '猫が来たら遊びます。') +
      (st.person_safety ? '人が写っている間は、消して待ちます。' : '人がいても消えません。人の顔が入る所は、遊ぶ範囲から外してください。') +
      (st.dark_safety ? '' : '部屋が暗すぎるときも消えません。猫も人も見えないので、光が当たってもよけられません。');
  $('personRow').hidden = $('lureRow').hidden = $('darkRow').hidden = !!st.always_on;
  $('darkOff').checked = !!st.dark_safety;
  $('hoursRow').hidden = !n; $('hoursOff').checked = !!st.hours_on; $('hoursText').textContent = n ? '（' + hours + '）' : '';
  $('personOff').checked = !!st.person_safety; $('idleLure').checked = !!st.idle_lure;
  $('styleRow').hidden = !!st.always_on || !st.idle_lure;
  if (document.activeElement !== $('lureStyle')) $('lureStyle').value = st.idle_lure_style;
  renderTimers();

  const off = $('offline');
  if (st.esp32 && !st.esp32.online) { off.textContent = 'ESP32 とつながっていません（電源と LAN・Wi-Fi を確認してください。IP アドレスが変わったときは、下の「メンテナンス」の「ESP32 を探す」）'; off.style.display = 'block'; }
  else if (st.esp32 && st.esp32.camera === 0) { off.textContent = 'カメラが動いていません（カメラのケーブルを確認してください）'; off.style.display = 'block'; }
  else if (st.video_lost) { off.textContent = 'ESP32 の映像が届きません。戻るまで、レーザーを消して待っています'; off.style.display = 'block'; }
  else off.style.display = 'none';
  // 自分からでない再起動が、この 1 時間にあったら知らせる
  const bad = (st.esp32_reboots || []).filter(r => r.reset !== 'software' && Date.now() - new Date(r.at) < 3600e3);
  $('rebooted').style.display = bad.length ? 'block' : 'none';
  if (bad.length) $('rebooted').textContent = 'ESP32 がこの 1 時間に ' + bad.length + ' 回、ひとりでに再起動しました（最後は ' + rebootText(bad[bad.length - 1]) + '）';

  $('today').textContent = fmtMin(st.today_play_s);
  const max = Math.max(60, ...st.recent.map(r => r[1]));
  $('bars').innerHTML = st.recent.map(r => '<div class="bar" title="' + fmtMin(r[1]) + '" style="height:' + (r[1] / max * 100) + '%"></div>').join('');
  $('days').innerHTML = st.recent.map(r => '<div>' + Number(r[0].slice(8)) + '日</div>').join('');

  const visionText = { off: '停止中', standby: '待機（ときどき確認）', active: '連続で認識中' }[st.vision] || st.vision;
  const rows = [
    ['猫', st.cat ? '見えています' : '–'],
    ['認識', st.detector + '・' + visionText + (st.vision === 'active' ? '（' + st.fps + ' fps）' : '')],
    ['見間違いとして除いた物', (st.ignored || []).length ? st.ignored.map(x => ({person: '人', cat: '猫'}[x] || x)).join('・') + 'に見える動かない物' : 'なし'],
    ['認識の速さ', st.detect_ms ? '1 枚 ' + st.detect_ms + ' ms' + (st.cat_model ? '（猫専用モデル）' : '') : '–'],
    ['映像の遅れ', st.latency_ms + ' ms'],
  ];
  const cam = st.esp32 && st.esp32.online && st.esp32.cam;
  if (cam) rows.push(['部屋の明るさ', st.too_dark ? '暗すぎて見えません' : cam.night ? '暗い（感度 ' + cam.gain + ' 倍・露光 ' + (1 << cam.night) + ' 倍）' : cam.gain >= 4 ? 'やや暗い（感度 ' + cam.gain + ' 倍）' : '明るい']);
  if (st.esp32 && st.esp32.online) rows.push(st.esp32.link === 'eth' ? ['ESP32 の接続', '有線 LAN'] : ['ESP32 の電波', st.esp32.rssi + ' dBm']);
  $('detail').innerHTML = rows.map(r => '<div class="row"><span>' + r[0] + '</span><span>' + r[1] + '</span></div>').join('');

  $('needcal').style.display = st.needs_calibration ? 'block' : 'none';
  renderAdjust();
  if (!zoneEditing) drawZones();
  renderArea();

  $('maint').hidden = !st.esp32;
  if (st.esp32) {
    const e = st.esp32;
    $('fwInfo').textContent = e.online
      ? 'ファームウェア ' + e.fw + '（' + (e.built || '') + '・' + (e.partition || '') + '）　起動から ' + fmtSpan(e.uptime_s || 0) +
        (e.mac ? '　IP ' + e.ip + '・MAC ' + e.mac : '')
      : 'ESP32 とつながっていません（' + st.esp32_host + ' へつなごうとしています）';
    const log = (st.esp32_reboots || []).slice(-5).reverse().map(r => '・' + r.at.slice(5, 16).replace('T', ' ') + '　' + rebootText(r));
    const total = e.boots ? '起動 ' + e.boots + ' 回（電圧の低下 ' + e.brownouts + '・電源が入った ' + e.power_ons + '・異常 ' + e.crashes + '）' : '';
    $('rebootLog').textContent = [total, log.length ? '最近の再起動:\\n' + log.join('\\n') : ''].filter(Boolean).join('\\n');
    $('motionBox').hidden = !(e.online && e.speed);
    if (e.online && e.speed && document.activeElement !== $('motion')) {
      const v = e.speed + ',' + e.accel, s = $('motion');
      if (![...s.options].some(o => o.value === v)) s.add(new Option('今の設定（' + Math.round(e.speed * 0.09) + '°/秒）', v));
      s.value = v;
    }
  }
  $('appVer').textContent = st.app ? 'アプリ ' + st.app : '';
}

const RESETS = { brownout: '電圧の低下', glitch: '電源の乱れ', poweron: '電源が入った', panic: 'プログラムの異常',
                 watchdog: 'プログラムの停止', software: '自分から再起動' };
function rebootText(r) { return (RESETS[r.reset] || '理由は不明') + (r.moving ? '・サーボが動いている最中' : ''); }

async function refresh() {
  try {
    const r = await fetch('/api/status', { cache: 'no-store' });
    st = await r.json();
  } catch (e) {
    $('label').textContent = 'NAS とつながっていません';
    $('toggle').disabled = true;
    return;
  }
  render();
}

$('toggle').onclick = async () => {
  if (!st) return;
  busy = true; render();
  try {
    const r = await fetch('/api/enabled', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                            body: JSON.stringify({ enabled: !st.enabled }) });
    st = await r.json();
  } finally { busy = false; render(); }
};

async function setAlways(on) {
  if (!st || !!st.always_on === on) return;
  if (on && !confirm('人や猫がいても消えず、ずっと光りながら動きます。\\n光の届く所に顔を近づけないでください。切り替えますか？')) return;
  try { await post('/api/always-on', { on }); } catch (e) { alert('切り替えられません: ' + e.message); }
  refresh();
}
$('modeCat').onclick = () => setAlways(false);
$('modeAlways').onclick = () => setAlways(true);

$('idleLure').onchange = async e => {
  try { await post('/api/idle-lure', { on: e.target.checked }); } catch (err) { alert('切り替えられません: ' + err.message); }
  refresh();
};

$('lureStyle').onchange = async e => {
  e.target.blur();
  try { await post('/api/idle-lure', { style: e.target.value }); } catch (err) { alert('切り替えられません: ' + err.message); }
  refresh();
};

// ---------------------------------------------------------------- タイマー（ON なら「止める → 始める」、OFF なら「始める → 止める」の順）
function renderTimers() {
  const t = st.timer, first = st.enabled ? 'stop' : 'start', order = st.enabled ? ['stop', 'start'] : ['start', 'stop'];
  const html = order.filter(k => t[k]).map(k => '<div class="timer"><span><b>' + t[k].at + '</b> に' + (k === 'stop' ? '止まります' : '始めます') +
    '（あと ' + fmtLeft(t[k].left_s) + '）' + (t[k].lit_from ? '<br><span class="hint">スケジュールの外なので、光るのは ' + t[k].lit_from + ' からです</span>' : '') +
    '</span><button class="small" data-cancel="' + k + '">取り消す</button></div>').join('');
  if ($('timers').dataset.html !== html) { $('timers').innerHTML = html; $('timers').dataset.html = html; }  // 押している最中に作り直さない
  $('tmStop').disabled = first !== 'stop' && !t.start;
  $('tmStart').disabled = first !== 'start' && !t.stop;
  if (!$('tmHint').dataset.error) $('tmHint').textContent = t[first] ? 'ON/OFF のボタンを押すと、そちらを優先します。' : st.enabled
    ? '「止める」を入れると、その後にまた「始める」時刻も決められます。' : '「始める」を入れると、その後に「止める」時刻も決められます。';
}
function fmtLeft(s) {
  const m = Math.ceil(s / 60), h = Math.floor(m / 60);
  return h ? h + ' 時間' + (m % 60 ? ' ' + m % 60 + ' 分' : '') : m + ' 分';
}
function tmShow() { $('tmMinBox').hidden = $('tmWhen').value !== 'min'; $('tmAt').hidden = $('tmWhen').value !== 'at'; }
$('tmWhen').onchange = tmShow;
async function setTimer(body) {
  try { const r = await post('/api/timer', body); st.timer = r.timer; delete $('tmHint').dataset.error; }
  catch (e) { $('tmHint').textContent = e.message; $('tmHint').dataset.error = 1; setTimeout(() => { delete $('tmHint').dataset.error; }, 6000); }
  render(); refresh();
}
function addTimer(kind) {
  const w = $('tmWhen').value;
  setTimer(w === 'at' ? { kind, at: $('tmAt').value } : { kind, in_min: parseFloat(w === 'min' ? $('tmMin').value : w) });
}
$('tmStop').onclick = () => addTimer('stop');
$('tmStart').onclick = () => addTimer('start');
$('timers').onclick = e => { const k = e.target.dataset.cancel; if (k) setTimer({ kind: k, cancel: true }); };

$('personOff').onchange = async e => {
  const on = e.target.checked;
  if (!on && !confirm('人が写っていても消えなくなります。\\n光の届く所に顔を近づけないでください。切り替えますか？')) { e.target.checked = true; return; }
  try { await post('/api/person-safety', { on }); } catch (err) { alert('切り替えられません: ' + err.message); }
  refresh();
};

$('darkOff').onchange = async e => {
  const on = e.target.checked;
  if (!on && !confirm('部屋が真っ暗でも光り続けます。猫も人も見えないので、体や顔に当たってもよけられません。\\n光の届く所に顔を近づけないでください。切り替えますか？')) { e.target.checked = true; return; }
  try { await post('/api/dark-safety', { on }); } catch (err) { alert('切り替えられません: ' + err.message); }
  refresh();
};
$('hoursOff').onchange = async e => {
  const on = e.target.checked;
  try {
    await post('/api/play-settings', { hours_on: on });
    if ($('playBox').open) { $('allDay').checked = !on || !wins.length; drawWins(); playHint(); }  // 下の欄と食い違わないように
  } catch (err) { alert('切り替えられません: ' + err.message); }
  refresh();
};

$('liveBtn').onclick = () => {
  const box = $('liveBox'), img = $('liveImg');
  if (box.hidden) { img.src = '/stream?t=' + Date.now(); box.hidden = false; $('liveBtn').textContent = 'ライブ映像を閉じる'; }
  else { img.removeAttribute('src'); box.hidden = true; $('liveBtn').textContent = 'ライブ映像を見る'; endZoneEdit(); endAreaEdit(); }
};

// ---------------------------------------------------------------- 禁止エリア（映像の上の四角。座標は 0〜1 の [左, 上, 右, 下]）
let zones = [], zoneEditing = false, selZone = -1, drag = null;
const ZONE_MIN = 0.03;
function clamp(v, lo, hi) { return Math.min(Math.max(v, lo), hi); }
function savedZones() { return (st && st.no_go_zones) || []; }
function drawZones() {
  const list = zoneEditing ? zones : savedZones(), box = $('zones');
  box.innerHTML = '';
  list.forEach((z, i) => {
    const d = document.createElement('div');
    d.className = 'zone' + (zoneEditing && i === selZone ? ' sel' : '');
    d.dataset.i = i;
    d.style.left = z[0] * 100 + '%'; d.style.top = z[1] * 100 + '%';
    d.style.width = (z[2] - z[0]) * 100 + '%'; d.style.height = (z[3] - z[1]) * 100 + '%';
    d.innerHTML = '<span class="lbl">禁止 ' + (i + 1) + '</span>';
    if (zoneEditing && i === selZone) ['nw', 'ne', 'sw', 'se'].forEach(c => {
      const h = document.createElement('div'); h.className = 'handle ' + c; h.dataset.c = c; d.appendChild(h);
    });
    box.appendChild(d);
  });
  $('zoneDel').disabled = selZone < 0;
}
function endZoneEdit() {
  zoneEditing = false; selZone = -1; drag = null;
  $('stage').classList.remove('editing'); $('zoneTools').hidden = true; $('zoneEdit').hidden = false;
  drawZones();
}
function stagePos(e) {
  const r = $('stage').getBoundingClientRect();
  return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
}
$('zoneEdit').onclick = () => {
  endAreaEdit();
  zones = savedZones().map(z => z.slice()); selZone = -1; zoneEditing = true;
  $('stage').classList.add('editing'); $('zoneTools').hidden = false; $('zoneEdit').hidden = true; $('zoneMsg').textContent = '';
  drawZones();
};
$('zoneAdd').onclick = () => {
  if (zones.length >= 20) { $('zoneMsg').textContent = '枠は 20 個までです'; return; }
  const k = zones.length % 5 * 0.04;
  zones.push([0.35 + k, 0.35 + k, 0.6 + k, 0.6 + k]);
  selZone = zones.length - 1; drawZones();
};
$('zoneDel').onclick = () => { if (selZone >= 0) { zones.splice(selZone, 1); selZone = -1; drawZones(); } };
$('zoneCancel').onclick = () => { endZoneEdit(); $('zoneMsg').textContent = ''; };
$('zoneSave').onclick = async () => {
  try {
    const r = await post('/api/no-go-zones', { zones });
    if (st) st.no_go_zones = r.zones;
    endZoneEdit();
    $('zoneMsg').textContent = r.zones.length ? '保存しました（' + r.zones.length + ' 個。すぐに反映されます）' : '禁止エリアをすべて消しました';
  } catch (e) { $('zoneMsg').textContent = '保存できません: ' + e.message; }
};
$('zones').addEventListener('pointerdown', e => {
  if (!zoneEditing) return;
  e.preventDefault();
  const zd = e.target.closest('.zone');
  if (!zd) { selZone = -1; drawZones(); return; }  // 枠の外を押したら選ぶのをやめる
  const i = +zd.dataset.i, [x, y] = stagePos(e);
  selZone = i;
  drag = { i, c: e.target.dataset.c || 'move', x, y, z: zones[i].slice() };
  $('zones').setPointerCapture(e.pointerId);
  drawZones();
});
$('zones').addEventListener('pointermove', e => {
  if (!drag) return;
  const [x, y] = stagePos(e), dx = x - drag.x, dy = y - drag.y;
  let [x1, y1, x2, y2] = drag.z;
  if (drag.c === 'move') {
    const w = x2 - x1, h = y2 - y1;
    x1 = clamp(x1 + dx, 0, 1 - w); y1 = clamp(y1 + dy, 0, 1 - h); x2 = x1 + w; y2 = y1 + h;
  } else {
    if (drag.c.includes('w')) x1 = clamp(x1 + dx, 0, x2 - ZONE_MIN);
    if (drag.c.includes('e')) x2 = clamp(x2 + dx, x1 + ZONE_MIN, 1);
    if (drag.c.includes('n')) y1 = clamp(y1 + dy, 0, y2 - ZONE_MIN);
    if (drag.c.includes('s')) y2 = clamp(y2 + dy, y1 + ZONE_MIN, 1);
  }
  zones[drag.i] = [x1, y1, x2, y2].map(v => Math.round(v * 1000) / 1000);
  drawZones();
});
['pointerup', 'pointercancel'].forEach(ev => $('zones').addEventListener(ev, () => { drag = null; }));

// ---------------------------------------------------------------- 遊ぶ範囲（映像の上に点を打って囲む。座標は 0〜1 の [横, 縦]）
let area = [], areaClosed = false, areaEditing = false, selPt = -1, ptDrag = null, areaPast = [], areaGrowing = false;
const AREA_MAX = 40;
function areaInfo() { return (st && st.play_area) || { drawn: [], used: [], reach: [], enough: true }; }
function areaKeep() { areaPast.push([area.map(p => p.slice()), areaClosed]); if (areaPast.length > 100) areaPast.shift(); }
function areaCrosses(a) {
  const side = (p, q, r) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]), n = a.length;
  for (let i = 0; i < n; i++) for (let j = i + 2; j < n; j++) {
    if ((j + 1) % n === i) continue;
    const p = a[i], q = a[(i + 1) % n], r = a[j], s = a[(j + 1) % n];
    if (side(p, q, r) * side(p, q, s) < 0 && side(r, s, p) * side(r, s, q) < 0) return true;
  }
  return false;
}
function areaBounds(a) {
  const xs = a.map(p => p[0]), ys = a.map(p => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}
function areaInside(x, y) {
  let inside = false;
  for (let i = 0, j = area.length - 1; i < area.length; j = i++) {
    const [ax, ay] = area[i], [bx, by] = area[j];
    if ((ay > y) !== (by > y) && x < (bx - ax) * (y - ay) / (by - ay) + ax) inside = !inside;
  }
  return inside;
}
function areaThin(a) {  // ほとんどまっすぐな所の点を省く（自動の範囲は点が多く、つまみにくいので）
  const out = a.map(p => p.slice());
  for (let again = true; again && out.length > 4;) {
    again = false;
    let bi = -1, bd = 0.012;
    out.forEach((p, i) => {
      const q = out[(i + out.length - 1) % out.length], r = out[(i + 1) % out.length], dx = r[0] - q[0], dy = r[1] - q[1];
      const d = Math.abs(dx * (p[1] - q[1]) - dy * (p[0] - q[0])) / Math.max(Math.hypot(dx, dy), 1e-9);
      if (d < bd) { bd = d; bi = i; }
    });
    if (bi >= 0) { out.splice(bi, 1); again = true; }
  }
  return out;
}
const CORNER_GAP = 17;  // つまみを、囲みの外側へこれだけ（画面の点）離す（角の点と重ならないように）
function drawArea() {
  const svg = $('areaSvg'), box = $('areaPts'), info = areaInfo();
  svg.innerHTML = ''; box.innerHTML = '';
  if (!areaEditing) return;
  const line = (tag, pts, cls) => {
    const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
    e.setAttribute('points', pts.map(p => p.join(',')).join(' ')); e.setAttribute('class', cls); svg.appendChild(e);
  };
  const bad = areaClosed && areaCrosses(area);
  if (info.reach.length) line('polygon', info.reach, 'reach');
  if (area.length > 1) line(areaClosed ? 'polygon' : 'polyline', area, 'shape' + (areaClosed ? '' : ' open') + (bad ? ' bad' : ''));
  area.forEach((p, i) => {
    const d = document.createElement('div');
    d.className = 'pt' + (i === selPt ? ' sel' : '') + (!areaClosed && i === 0 ? ' first' : '');
    d.dataset.i = i; d.style.left = p[0] * 100 + '%'; d.style.top = p[1] * 100 + '%';
    box.appendChild(d);
  });
  if (areaClosed) {
    const [x1, y1, x2, y2] = areaBounds(area);
    line('polygon', [[x1, y1], [x2, y1], [x2, y2], [x1, y2]], 'frame');
    [['nw', x1, y1], ['ne', x2, y1], ['sw', x1, y2], ['se', x2, y2]].forEach(([c, x, y]) => {
      const d = document.createElement('div'), gx = c[1] === 'w' ? -CORNER_GAP : CORNER_GAP, gy = c[0] === 'n' ? -CORNER_GAP : CORNER_GAP;
      d.className = 'corner ' + c; d.dataset.c = c;
      d.style.left = 'calc(' + x * 100 + '% + ' + gx + 'px)'; d.style.top = 'calc(' + y * 100 + '% + ' + gy + 'px)';
      box.appendChild(d);
    });
  }
  $('areaUndo').disabled = !areaPast.length; $('areaDel').disabled = selPt < 0;
  $('areaNew').disabled = !area.length; $('areaAuto').disabled = !info.drawn.length;
  $('areaSave').disabled = !areaClosed || bad;
  $('areaHow').textContent = bad ? '線が交差しています。点を動かして、交差しないようにしてください。'
    : !areaClosed ? '床の遊ばせたい所を、映像の上でタップして点を打ちながら囲みます。' +
        (area.length < 3 ? 'まず 3 つ以上の点を打ってください。' : '最初の点（青）をタップすると、囲み終わります。')
    : '緑の四角をドラッグすると大きさが、囲みの中をドラッグすると場所が変わります。丸い点を動かすと形が変わり、線をタップすると点が増えます。' +
        (info.reach.length ? '白い点線は、今レーザーが届く所です（はみ出した所は、保存のあとに測ると届きます）。' : '') + '人の顔が来る所・窓・鏡は入れないでください。';
}
function endAreaEdit() {
  areaEditing = false; selPt = -1; ptDrag = null;
  $('stage').classList.remove('drawing'); $('areaTools').hidden = true; $('areaEdit').hidden = false;
  drawArea(); renderArea();
}
function renderArea() {
  const info = areaInfo(), calibrating = st && st.maintenance && st.maintenance.mode === 'calibrating';
  const m = (st && st.maintenance) || {}, res = m.result, got = Math.floor((info.covered || 0) * 100) + '%';
  $('areaGrow').hidden = areaEditing || calibrating || !st || !info.drawn.length || info.enough;
  $('areaGrow').textContent = '囲んだ所まで届くように測る（' + (st && st.needs_calibration ? '約 6 分' : '今は ' + got + '・約 4 分') + '）';
  $('areaStop').hidden = !calibrating;
  $('liveLegend').hidden = areaEditing || !info.used.length;
  $('liveLegend').textContent = '水色の線の中が、今レーザーが動く所です' +
    (info.drawn.length && !info.enough ? '（囲んだ所の ' + got + '。残りは、まだレーザーが届いていません）。' : '。') + '赤い丸はレーザーの狙い、赤い枠は禁止エリアです。';
  if (calibrating) { areaGrowing = true; $('areaMsg').textContent = '測っています… ' + (m.message || ''); }
  else if (areaGrowing && res) {
    areaGrowing = false;
    $('areaMsg').textContent = !res.ok ? '測れませんでした: ' + res.error
      : !info.drawn.length || info.enough ? '終わりました。遊ぶ範囲の全部に、レーザーが届きます。'
      : '終わりました。囲んだ所の ' + got + ' に届きます。残りは、家具の陰や映像の端などで、光が写らない所です。';
  }
}
async function startArea() {
  if (!confirm('囲んだ所でレーザーを点滅させて、届くように測ります（約 3〜6 分）。\\n' + (st.needs_calibration ? '最初に、光が写る向きを探して部屋のあちこちを照らします。猫と人が部屋にいないことを確かめてください。' : '猫がいてもかまいません。猫のそばは後回しにして測ります。\\n光の届く所に顔を近づけないでください。') + '\\n始めますか？')) return;
  try {
    await post('/api/calibrate', { area: true });
    areaGrowing = true; $('areaMsg').textContent = '測っています…'; await refresh();
  } catch (e) { $('areaMsg').textContent = '始められません: ' + e.message; }
}
$('areaGrow').onclick = startArea;
$('areaStop').onclick = () => post('/api/calibrate/cancel').catch(() => {});
$('areaEdit').onclick = () => {
  endZoneEdit(); $('zoneMsg').textContent = '';
  const info = areaInfo();  // まだ囲んでいなければ、今の範囲（自動）から始める
  area = info.drawn.length ? info.drawn.map(p => p.slice()) : areaThin(info.used); areaClosed = area.length > 2; areaPast = []; selPt = -1; areaEditing = true;
  $('stage').classList.add('drawing'); $('areaTools').hidden = false; $('areaEdit').hidden = true; $('areaMsg').textContent = '';
  drawArea(); renderArea();
};
$('areaUndo').onclick = () => { if (areaPast.length) { [area, areaClosed] = areaPast.pop(); selPt = -1; drawArea(); } };
$('areaDel').onclick = () => {
  if (selPt < 0) return;
  areaKeep(); area.splice(selPt, 1); selPt = -1;
  if (area.length < 3) areaClosed = false;
  drawArea();
};
$('areaNew').onclick = () => { if (area.length) areaKeep(); area = []; areaClosed = false; selPt = -1; drawArea(); };
$('areaCancel').onclick = () => { endAreaEdit(); $('areaMsg').textContent = ''; };
async function saveArea(list) {
  try {
    const r = await post('/api/play-area', { area: list });
    endAreaEdit(); await refresh();
    $('areaMsg').textContent = !r.drawn.length ? '自動に戻しました（レーザーが届く所の全体で遊びます）'
      : r.enough ? '保存しました。すぐに反映されます。'
      : r.covered > 0 ? '保存しました。囲んだ所のうち、今レーザーが届くのは ' + Math.floor(r.covered * 100) + '% です（届く所だけで遊びます）。'
      : '保存しました。囲んだ所には、まだレーザーが届きません（測るまで遊びません）。';
    if (r.drawn.length && !r.enough) startArea();
  } catch (e) { $('areaMsg').textContent = '保存できません: ' + e.message; }
}
$('areaSave').onclick = () => saveArea(area);
$('areaAuto').onclick = () => { if (confirm('囲んだ範囲を消して、レーザーが届く所の全体で遊ぶように戻します。よいですか？')) saveArea([]); };
function nearestEdge(x, y) {  // 点を足す所（いちばん近い辺の終わり側の番号）と、そこまでの距離（映像の幅に対する割合）
  const r = $('stage').getBoundingClientRect(), k = r.height / r.width;
  let best = area.length, bd = Infinity;
  area.forEach((a, i) => {
    const b = area[(i + 1) % area.length], dx = b[0] - a[0], dy = (b[1] - a[1]) * k;
    const t = clamp(((x - a[0]) * dx + (y - a[1]) * k * dy) / Math.max(dx * dx + dy * dy, 1e-9), 0, 1);
    const d = Math.hypot(a[0] + t * dx - x, (a[1] - y) * k + t * dy);
    if (d < bd) { bd = d; best = i + 1; }
  });
  return [best, bd];
}
const AREA_MIN = 0.05;  // 囲みの縦・横は、これより小さくしない
function areaWhole(g, dx, dy) {
  const [x1, y1, x2, y2] = g.b, c = g.whole;
  let n;
  if (c === 'move') {
    dx = clamp(dx, -x1, 1 - x2); dy = clamp(dy, -y1, 1 - y2);
    n = [x1 + dx, y1 + dy, x2 + dx, y2 + dy];
  } else {
    n = [c[1] === 'w' ? clamp(x1 + dx, 0, x2 - AREA_MIN) : x1, c[0] === 'n' ? clamp(y1 + dy, 0, y2 - AREA_MIN) : y1,
         c[1] === 'e' ? clamp(x2 + dx, x1 + AREA_MIN, 1) : x2, c[0] === 's' ? clamp(y2 + dy, y1 + AREA_MIN, 1) : y2];
  }
  const fit = (v, a, b, p, q) => Math.round((p + (v - a) / Math.max(b - a, 1e-6) * (q - p)) * 1e4) / 1e4;
  return g.base.map(p => [fit(p[0], x1, x2, n[0], n[2]), fit(p[1], y1, y2, n[1], n[3])]);
}
$('areaPts').addEventListener('pointerdown', e => {
  if (!areaEditing || ptDrag) return;
  e.preventDefault();
  const [x, y] = stagePos(e).map(v => clamp(v, 0, 1)), hit = e.target.closest('.pt'), corner = e.target.closest('.corner');
  const [edge, far] = areaClosed ? nearestEdge(x, y) : [area.length, 0];
  if (corner || (!hit && areaClosed && far > 0.04)) {  // つまみ = 大きさ、囲みの中 = 場所
    selPt = -1;
    if (corner || areaInside(x, y)) {
      const [sx, sy] = stagePos(e);
      ptDrag = { whole: corner ? corner.dataset.c : 'move', x: sx, y: sy, base: area.map(p => p.slice()), b: areaBounds(area), moved: false };
    }
  } else if (hit) {
    selPt = +hit.dataset.i;
    ptDrag = { i: selPt, x, y, p: area[selPt].slice(), moved: false, close: !areaClosed && selPt === 0 && area.length > 2 };
  } else {
    if (area.length >= AREA_MAX) { $('areaMsg').textContent = '点は ' + AREA_MAX + ' 個までです'; return; }
    areaKeep();
    selPt = edge;
    area.splice(selPt, 0, [x, y].map(v => Math.round(v * 1000) / 1000));
    ptDrag = { i: selPt, x, y, p: area[selPt].slice(), moved: true, close: false };  // 押したまま動かせば、置く所を直せる
  }
  if (ptDrag) $('areaPts').setPointerCapture(e.pointerId);
  drawArea();
});
$('areaPts').addEventListener('pointermove', e => {
  if (!ptDrag) return;
  const [x, y] = stagePos(e), dx = x - ptDrag.x, dy = y - ptDrag.y;
  if (!ptDrag.moved) {
    if (Math.hypot(dx, dy) < 0.012) return;  // 指の小さなぶれでは動かさない
    areaKeep(); ptDrag.moved = true;
  }
  if (ptDrag.whole) { area = areaWhole(ptDrag, dx, dy); drawArea(); return; }
  area[ptDrag.i] = [clamp(ptDrag.p[0] + dx, 0, 1), clamp(ptDrag.p[1] + dy, 0, 1)].map(v => Math.round(v * 1000) / 1000);
  drawArea();
});
$('areaPts').addEventListener('pointerup', () => {
  if (ptDrag && ptDrag.close && !ptDrag.moved) { areaKeep(); areaClosed = true; selPt = -1; }
  ptDrag = null; drawArea();
});
$('areaPts').addEventListener('pointercancel', () => { ptDrag = null; });

$('liveImg').onclick = e => {
  const r = e.target.getBoundingClientRect();
  pts.push('[' + ((e.clientX - r.left) / r.width).toFixed(3) + ', ' + ((e.clientY - r.top) / r.height).toFixed(3) + ']');
  $('pts').textContent = pts.join(', ') + '\\nfinish_point = ' + pts[pts.length - 1];
};
$('clearPts').onclick = () => { pts = []; $('pts').textContent = '（まだ記録していません）'; };

// ---------------------------------------------------------------- スケジュール・間欠運転・休憩（開いたときに今の値を入れ、書き換えている間は上書きしない）
const DAYS = '月火水木金土日', WIN_MAX = 14;
let wins = [];  // { days: [0〜6（0 = 月）], from: '07:00', to: '23:00' }
function mins(s) { return Math.round(s / 60 * 10) / 10; }
function fillPlay() {
  if (!st) return;
  wins = st.schedule.map(w => ({ days: w.days.slice(), from: w.from, to: w.to }));
  $('allDay').checked = !wins.length || !st.hours_on;
  $('intv').checked = st.interval.on;
  $('onMin').value = mins(st.interval.on_s); $('offMin').value = mins(st.interval.off_s);
  $('sessMin').value = mins(st.session_max_s); $('coolMin').value = mins(st.cooldown_s ?? 1800);
  drawWins(); playHint();
}
function drawWins() {
  const all = $('allDay').checked;
  $('wins').hidden = $('winAdd').hidden = all;
  $('wins').innerHTML = wins.map((w, i) => '<div class="win" data-i="' + i + '"><div class="days">' +
    [...DAYS].map((d, k) => '<button class="chip' + (w.days.includes(k) ? ' on' : '') + '" data-day="' + k + '">' + d + '</button>').join('') +
    '</div><div class="row field" style="border:none;padding:0"><span><input type="time" data-k="from" value="' + w.from + '"> 〜 <input type="time" data-k="to" value="' + w.to +
    '"></span><button class="small" data-del="1">消す</button></div></div>').join('');
}
function playHint() {
  const all = $('allDay').checked, iv = $('intv').checked, out = [];
  $('onMin').disabled = $('offMin').disabled = !iv;
  $('sessMin').disabled = $('coolMin').disabled = iv;
  if (!all && wins.some(w => w.from && w.to && w.from > w.to && w.to !== '00:00')) out.push('終わりのほうが早い時間帯は、夜をまたいで翌日まで動きます（曜日は、始まる日の曜日です）。');
  if (!all && wins.some(w => w.from === '00:00' && w.to === '00:00')) out.push('00:00 〜 00:00 は、その日の一日中です。');
  if (iv) out.push('間欠運転の間は、1 回の長さと遊んだ後の休憩は使いません。');
  $('playHint').textContent = out.join(' ');
}
$('playBox').addEventListener('toggle', () => { if ($('playBox').open) { fillPlay(); $('playMsg').textContent = ''; } });
$('allDay').onchange = () => { if (!$('allDay').checked && !wins.length) wins = [{ days: [0, 1, 2, 3, 4, 5, 6], from: '07:00', to: '23:00' }]; drawWins(); playHint(); };
$('intv').onchange = playHint;
$('winAdd').onclick = () => {
  if (wins.length >= WIN_MAX) { $('playMsg').textContent = '時間帯は ' + WIN_MAX + ' 個までです'; return; }
  wins.push({ days: [0, 1, 2, 3, 4, 5, 6], from: '18:00', to: '20:00' }); drawWins(); playHint();
};
$('wins').addEventListener('input', e => { const w = wins[e.target.closest('.win').dataset.i], k = e.target.dataset.k; if (k) { w[k] = e.target.value; playHint(); } });
$('wins').addEventListener('click', e => {
  const box = e.target.closest('.win'), d = e.target.dataset.day;
  if (!box) return;
  const w = wins[box.dataset.i];
  if (e.target.dataset.del) wins.splice(box.dataset.i, 1);
  else if (d !== undefined) w.days = w.days.includes(+d) ? w.days.filter(x => x !== +d) : [...w.days, +d].sort();
  else return;
  drawWins(); playHint();
});
$('playSave').onclick = async () => {
  const all = $('allDay').checked, v = id => parseFloat($(id).value) * 60;
  const n = { interval_on_s: v('onMin'), interval_off_s: v('offMin'), session_max_s: v('sessMin'), cooldown_s: v('coolMin') };
  if ((!all && wins.some(w => !w.from || !w.to)) || Object.values(n).some(isNaN)) { $('playMsg').textContent = '空の欄があります'; return; }
  if (!all && !wins.length) { $('playMsg').textContent = '時間帯がありません。追加するか、「いつでも動かす」を選んでください'; return; }
  if (!all && wins.some(w => !w.days.length)) { $('playMsg').textContent = '曜日を選んでいない時間帯があります'; return; }
  // いつでも動かすときは、決めてある時間帯を消さずに残す（戻せるように）
  const hours = all ? {} : { active_hours: wins.map(w => (w.days.length === 7 ? '' : w.days.map(d => DAYS[d]).join('') + ' ') + w.from + '-' + w.to).join(', ') };
  try {
    await post('/api/play-settings', { ...hours, hours_on: !all, interval: $('intv').checked, ...n });
    await refresh(); fillPlay();
    $('playMsg').textContent = '保存しました。すぐに反映されます';
  } catch (e) { $('playMsg').textContent = '保存できません: ' + e.message; }
};

// ---------------------------------------------------------------- 調整
let aimSending = false, aimQueued = false, aimInit = false;
function renderAdjust() {
  const sv = st.servo, m = st.maintenance || {};
  if (!aimInit) {
    $('pan').max = sv.range; $('tilt').max = sv.range;
    $('pan').value = sv.pan; $('tilt').value = sv.tilt; aimInit = true;
  }
  $('panVal').textContent = $('pan').value + '°';
  $('tiltVal').textContent = $('tilt').value + '°';
  $('limits').textContent = '今の可動範囲（自動）: パン ' + sv.pan_min + '〜' + sv.pan_max + '°・チルト ' + sv.tilt_min + '〜' + sv.tilt_max + '°';
  const calibrating = m.mode === 'calibrating';
  $('calBtn').disabled = calibrating;
  $('calCancel').hidden = !calibrating;
  if (calibrating) $('calMsg').textContent = '位置合わせ中… ' + (m.message || '');
  else if (m.result) $('calMsg').textContent = m.result.ok
    ? '完了しました（' + m.result.points + ' 点・誤差 ' + m.result.rms_px + ' px・映像の遅れ ' + m.result.latency_ms + ' ms）。誤差は 3 px 以下が目安です。'
    : '失敗しました: ' + m.result.error;
  else if (st.calibration) $('calMsg').textContent = '前回の結果: ' + st.calibration.points + ' 点・誤差 ' + st.calibration.rms_px + ' px';
  $('calImg').hidden = !(st.calibration || (m.result && m.result.ok));
}
async function post(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}
async function sendAim() {
  if (aimSending) { aimQueued = true; return; }
  aimSending = true;
  try {
    await post('/api/aim', { pan: +$('pan').value, tilt: +$('tilt').value, laser: $('aimLaser').checked });
    $('limitMsg').textContent = '';
  } catch (e) { $('limitMsg').textContent = '動かせません: ' + e.message; }
  aimSending = false;
  if (aimQueued) { aimQueued = false; sendAim(); }
}
['pan', 'tilt'].forEach(id => $(id).addEventListener('input', () => {
  $(id + 'Val').textContent = $(id).value + '°'; sendAim();
}));
$('aimLaser').onchange = sendAim;
$('centerBtn').onclick = async () => {
  $('aimLaser').checked = false;
  $('pan').value = $('tilt').value = 90;
  try { await post('/api/aim', { pan: 90, tilt: 90, laser: false, hold_s: 600 }); $('centerMsg').textContent = '90° で止めています（10 分たつと力を抜きます）'; }
  catch (e) { $('centerMsg').textContent = '動かせません: ' + e.message; }
};
$('centerStop').onclick = async () => { await post('/api/aim/stop').catch(() => {}); $('centerMsg').textContent = ''; };
$('calCancel').onclick = () => post('/api/calibrate/cancel').catch(() => {});
$('findBtn').onclick = async () => {
  $('findBtn').disabled = true; $('findMsg').textContent = '探しています…（10 秒ほど）';
  try { const r = await post('/api/esp32/find'); $('findMsg').textContent = r.changed ? r.host + ' で見つかりました。つなぎ替えました' : r.host + ' で見つかりました'; refresh(); }
  catch (e) { $('findMsg').textContent = e.message; }
  $('findBtn').disabled = false;
};
$('motion').onchange = async () => {
  const [speed, accel] = $('motion').value.split(',').map(Number);
  $('motion').blur();
  try { await post('/api/esp32/motion', { speed, accel }); $('motionMsg').textContent = '変えました（ESP32 に保存されます）'; }
  catch (e) { $('motionMsg').textContent = '変えられません: ' + e.message; }
};
$('stopAim').onclick = async () => { $('aimLaser').checked = false; await post('/api/aim/stop').catch(() => {}); };
$('calBtn').onclick = async () => {
  $('aimLaser').checked = false;
  if (areaInfo().drawn.length) { await startArea(); $('calMsg').textContent = $('areaMsg').textContent; return; }
  if (st.needs_calibration) { $('calMsg').textContent = '先に、上の「ライブ映像を見る」→「遊ぶ範囲を変える」で、遊ばせたい所を囲んで保存してください。'; return; }
  if (!confirm('今の可動範囲でレーザーを点滅させます（約 3 分）。猫と人がいないことを確認しましたか？')) return;
  try { await post('/api/calibrate'); refresh(); } catch (e) { $('calMsg').textContent = '開始できません: ' + e.message; }
};

$('fwBtn').onclick = () => {
  const f = $('fwFile').files[0];
  if (!f) { $('fwMsg').textContent = 'ファイルを選んでください'; return; }
  if (!confirm(f.name + ' を書き込みます。書き換え中はレーザーとサーボが止まり、終わると ESP32 が再起動します。よろしいですか？')) return;
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/esp32/firmware');
  xhr.upload.onprogress = e => { if (e.lengthComputable) $('fwMsg').textContent = '送信中… ' + Math.round(e.loaded / e.total * 100) + '%'; };
  xhr.onload = () => {
    let r = {}; try { r = JSON.parse(xhr.responseText); } catch (e) {}
    $('fwMsg').textContent = xhr.status === 200
      ? '版 ' + (r.fw || '?') + ' に書き換えました。ESP32 が再起動します（1 分ほどで上の版の表示が変わります）。\\n新しい版で Wi-Fi につながらない場合は、自動で前の版に戻ります。'
      : '失敗しました: ' + (r.error || xhr.status);
    $('fwBtn').disabled = false;
  };
  xhr.onerror = () => { $('fwMsg').textContent = '送信に失敗しました'; $('fwBtn').disabled = false; };
  $('fwBtn').disabled = true;
  xhr.send(f);
};
$('rebootBtn').onclick = async () => {
  if (!confirm('ESP32 を再起動しますか？')) return;
  const r = await fetch('/api/esp32/reboot', { method: 'POST' });
  const j = await r.json().catch(() => ({}));
  $('fwMsg').textContent = r.ok ? '再起動しています…' : '失敗しました: ' + (j.error || r.status);
};

function start() { refresh(); timer = setInterval(refresh, 2000); }
function stop() { clearInterval(timer); timer = null; }
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    stop(); if (!$('liveBox').hidden) $('liveBtn').click();
    if ($('aimLaser').checked) { $('aimLaser').checked = false; post('/api/aim/stop').catch(() => {}); }
  }
  else if (!timer) start();
});
start();
</script>
</body></html>
"""
