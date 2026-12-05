// UI のうち DOM に触らないロジック(HTML の文字列の組み立てを含む)。
// テストは tests/static/ui.test.js(`npm test`)。DOM の配線は main.js。

export const CMD_KEYS = ['start', 'stop', 'restart', 'status', 'stats', 'terminal', 'log'];
export const LABEL = { running:'実行中', stopped:'停止', exited:'終了', crashed:'異常終了',
  starting:'起動中', stopping:'停止中', restarting:'再起動中', unknown:'不明' };
// 実行中とみなす状態(ID を変更できない)
export const BUSY_STATES = ['running', 'starting', 'stopping', 'restarting'];

export const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const fmtMem = b => b >= 2**30 ? (b/2**30).toFixed(2)+' GB' : (b/2**20).toFixed(1)+' MB';
export const fmtUp = s => { s = Math.floor(s); const h = Math.floor(s/3600), m = Math.floor(s%3600/60); return h ? `${h}h${m}m` : m ? `${m}m${s%60}s` : `${s}s`; };

// API のエラー応答の detail を、画面に出す文にする
export function errorMessage(detail) {
  // 入力の検証エラー(422)は [{msg: "Value error, ..."}] の形で来る
  if (Array.isArray(detail)) detail = detail.map(x => String(x.msg ?? JSON.stringify(x)).replace(/^Value error, /, '')).join(' / ');
  return typeof detail === 'string' ? detail : JSON.stringify(detail);
}

export function spark(vals, max) {
  if (vals.length < 2) return '<svg class="spark"></svg>';
  max = Math.max(max ?? 0, ...vals, 1e-9);
  const pts = vals.map((v,i) => `${(i/(vals.length-1)*90).toFixed(1)},${(21 - v/max*20).toFixed(1)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 90 22"><polyline points="${pts}"/></svg>`;
}

// http(s) の URL をリンクにする。scheme を限定しているので javascript: などは通らない。
// 末尾の句読点・閉じ括弧は URL に含めない。
export function linkify(text) {
  let out = '', last = 0;
  for (const m of text.matchAll(/https?:\/\/[^\s<>"'`]+/g)) {
    const url = m[0].replace(/[.,;:!?)\]}、。]+$/, '');
    out += esc(text.slice(last, m.index)) + `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(url)}</a>`;
    last = m.index + url.length;
  }
  return out + esc(text.slice(last));
}

// 起動・停止・再起動のボタンを押せるか(can*)と、コマンドが未設定で使えないか(no*)。
// CLI: 実行中かどうかだけで決まる。カスタム型: 操作の実行中(busy)は何も受け付けない。
// 「起動中」の待ち(busy でない)の間は停止できる。状態コマンドがなければ state は 'none'
// で、状態による制限はない。コマンドが未設定の操作は使えない(手動で行う運用)。
// 再起動は、再起動コマンドか、起動と停止の両方があるときだけできる(サーバー側の begin と同じ規則)
export function availability(p) {
  const run = p.state === 'running';
  if (p.kind !== 'custom') return { canStart: !run, canStop: run, canRestart: run };
  const c = p.commands;
  const noStart = !c.start, noStop = !c.stop, noRestart = !c.restart && !(c.start && c.stop);
  return {
    noStart, noStop, noRestart,
    canStart: !p.busy && !noStart && !['running', 'starting'].includes(p.state),
    canStop: !p.busy && !noStop && p.state !== 'stopped',
    canRestart: !p.busy && !noRestart,
  };
}

// 一覧の1件分のカード
export function cardHtml(p) {
  const custom = p.kind === 'custom', run = p.state === 'running', c = p.commands;
  const { canStart, canStop, canRestart, noStart, noStop, noRestart } = availability(p);
  const cpuMem = (p.cpu !== undefined ? `<span>CPU <b>${p.cpu.toFixed(1)}%</b> ${spark(p.cpu_hist, 5)}</span>` : '')
    + (p.mem !== undefined ? `<span>MEM <b>${fmtMem(p.mem)}</b> ${spark(p.mem_hist)}</span>` : '');
  // 統計コマンドがあれば、行の先頭にモニタのチェックボックスを出す(統計を定期的に取るか)
  const monitorBox = custom && c.stats
    ? `<label class="inline" title="有効にすると統計コマンドを定期的に実行します。取得できない状態が続くと自動で外れます"><input type="checkbox" data-a="monitor" ${p.monitor ? 'checked' : ''}> モニタ</label>` : '';
  const stats = custom ? (monitorBox + cpuMem)
    : run ? `${cpuMem}<span>プロセス数 <b>${p.nproc}</b></span><span>PID <b>${p.pid}</b></span><span>稼働 <b>${fmtUp(p.uptime)}</b></span>`
    : (p.exit_code !== undefined ? `<span>exit code <b>${p.exit_code}</b></span>` : '');
  // 状態コマンドの出力やエラーは外部由来のテキストなので、必ずエスケープする
  const sub = custom
    ? `<div class="detail">${esc(p.detail || '')}${p.error ? ` <span class="error">${esc(p.error)}</span>` : ''}</div>`
    : `<div class="cmd" title="${esc(p.command)}">${esc(p.command)}</div>`;
  return `<div class="card" data-id="${esc(p.id)}">
    <div><span class="handle" draggable="true" title="ドラッグで並べ替え">⠿</span><span class="name">${esc(p.name)}</span>${custom ? '<span class="kind">カスタム</span>' : ''}${p.state === 'none' ? '' : `<span class="badge ${esc(p.state)}">${LABEL[p.state] ?? esc(p.state)}</span>`}
      ${sub}</div>
    <div class="actions">
      <button data-a="start" ${canStart?'':'disabled'} ${noStart?'title="起動コマンドが未設定です"':''}>起動</button>
      <button data-a="stop" ${canStop?'':'disabled'} ${noStop?'title="停止コマンドが未設定です"':''}>停止</button>
      <button data-a="restart" ${canRestart?'':'disabled'} ${noRestart?'title="再起動コマンド、または起動・停止両方のコマンドが未設定です"':''}>再起動</button>
      <button data-a="log">ログ</button>
      ${p.url ? `<a class="btn" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" title="${esc(p.url)}">🌐</a>` : ''}
      ${custom ? '' : '<button data-a="open-explorer" title="作業フォルダをエクスプローラで開く">📁</button>'}
      ${!custom ? '<button data-a="open-terminal" title="作業フォルダでターミナルを開く">&gt;_</button>'
        : c.terminal ? '<button data-a="open-terminal" title="ターミナルコマンドを実行する">&gt;_</button>' : ''}
      <button data-a="edit">編集</button>
      <button data-a="copy" title="この設定をもとに新しい項目を追加する">複製</button>
      <button data-a="del">削除</button>
    </div>
    ${stats ? `<div class="stats">${stats}</div>` : ''}
  </div>`;
}

// 名前から ID の候補を作る(ID 欄の入力補助)。全角英数は NFKC で半角にし、小文字にして、
// 前後の空白を除いたうえで、途中の空白(連続は1つにまとめて)は「-」にする。
// ID に使えない文字(日本語や記号)は捨てる。先頭の「-」は使えないので除き、32 文字までにする。
// 使える文字が残らなければ空文字(利用者が決める)。
export function idFromName(name) {
  return name.normalize('NFKC').trim().toLowerCase().replace(/\s+/g, '-')
    .replace(/[^a-z0-9_-]/g, '').replace(/^-+/, '').slice(0, 32);
}

// 複製した項目の名前の初期値(一覧で元と見分けるため。保存前に利用者が直せる)
export function copyName(name) {
  return `${name} のコピー`;
}

export function listHtml(programs) {
  return programs.map(cardHtml).join('') || '<p style="color:var(--mu)">プログラムが未登録です。「＋ 追加」から登録してください。</p>';
}

// テンプレートの入力値(vals: 名前 → 入力文字列)を検証して、各コマンドの {{名前}} を
// 置き換えた結果を返す。不正なら Error(メッセージは画面にそのまま出す)。
// 値はコマンド文字列に埋め込むので、引用符などで意図しないコマンドにならないよう pattern で制限する。
// 置き換えるのは宣言した名前だけ({{.State.Status}} などはそのまま)
export function expandTemplate(t, vals) {
  const used = {};
  for (const ph of t.placeholders) {
    const v = (vals[ph.name] ?? '').trim();
    if (!v) {
      if (ph.required === false) { used[ph.name] = ''; continue; }  // 任意の値。空なら pattern は見ない
      throw new Error(`「${ph.name}」を入力してください`);
    }
    if (ph.pattern !== undefined) {
      let re;
      try { re = new RegExp(ph.pattern); } catch { throw new Error(`テンプレートの pattern が正規表現として不正です(${ph.name})`); }
      if (!re.test(v)) throw new Error(ph.error ?? `「${ph.name}」の形式が正しくありません`);
    }
    used[ph.name] = v;
  }
  return Object.fromEntries(CMD_KEYS.map(k => [k, (t.commands[k] ?? '')
    .replace(/\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}/g, (m, n) => Object.hasOwn(used, n) ? used[n] : m)]));
}

// ID を変更してよいか。blocked: 実行中(と分かる)なので変更させない。
// unsure: 状態が不明・状態コマンドなしのカスタム型で、実行中かどうかを確かめられない
export function renameCheck(p) {
  return {
    blocked: !!p && (!!p.busy || BUSY_STATES.includes(p.state)),
    unsure: p?.kind === 'custom' && ['unknown', 'none'].includes(p.state),
  };
}

// 並べ替え: ids から from を抜き、to の前(after なら後ろ)に入れた新しい並び。to がなければ元のまま
export function moveId(ids, from, to, after) {
  if (from === to || !ids.includes(to)) return [...ids];
  const out = ids.filter(i => i !== from);
  out.splice(out.indexOf(to) + (after ? 1 : 0), 0, from);
  return out;
}
