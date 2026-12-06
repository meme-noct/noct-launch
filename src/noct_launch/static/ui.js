// UI のうち DOM に触らないロジック(HTML の文字列の組み立てを含む)。
// テストは tests/static/ui.test.js(`npm test`)。DOM の配線は main.js。

export const CMD_KEYS = ['start', 'stop', 'restart', 'status', 'metrics', 'terminal', 'log'];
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
  // メトリクスコマンドがあれば、行の先頭にモニタのチェックボックスを出す(メトリクスを定期的に取るか)
  const monitorBox = custom && c.metrics
    ? `<label class="inline" title="有効にするとメトリクスコマンドを定期的に実行します。取得できない状態が続くと自動で外れます"><input type="checkbox" data-a="monitor" ${p.monitor ? 'checked' : ''}> モニタ</label>` : '';
  const metrics = custom ? (monitorBox + cpuMem)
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
      <button data-a="copy" title="この設定をもとに新しいユニットを追加する">複製</button>
      <button data-a="del">削除</button>
    </div>
    ${metrics ? `<div class="metrics">${metrics}</div>` : ''}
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

// 複製したユニットの名前の初期値(一覧で元と見分けるため。保存前に利用者が直せる)
export function copyName(name) {
  return `${name} のコピー`;
}

// ---- グループ ----
// ユニットの group にグループ名を持つ。グループの並び順と空のグループはサーバーの /api/groups。
// Default はグループが未設定のユニットの受け皿で、名前の変更・削除はできない(サーバーも拒否する)
export const DEFAULT_GROUP = 'Default';
export const groupOf = p => p.group || DEFAULT_GROUP;

// 一覧に出すグループと、それぞれのユニット(units の順)。groups はサーバーのグループの並び。
// ユニットが使っているのに groups に無いグループ(取得の行き違い)は末尾に足す。
// 空のグループ(Default を含む)も出す。ドラッグでユニットを移す先として見出しが要るため
export function groupView(units, groups) {
  const names = [...groups];
  for (const p of units) if (!names.includes(groupOf(p))) names.push(groupOf(p));
  return names.map(name => ({ name, items: units.filter(p => groupOf(p) === name) }));
}

// グループ1つ分(見出しとユニット)。閉じているグループはユニットを描かない
function groupHtml(g, i, n, collapsed) {
  const closed = collapsed.has(g.name), def = g.name === DEFAULT_GROUP;
  const body = g.items.map(cardHtml).join('')
    || '<div class="group-empty">ユニットはありません(カードの「⠿」をここへドラッグすると移動できます)</div>';
  return `<section class="group" data-group="${esc(g.name)}">
    <div class="group-head">
      <button class="toggle" data-g="toggle" aria-expanded="${!closed}" title="${closed ? '開く' : '閉じる'}"><span class="arrow">${closed ? '▸' : '▾'}</span> <span class="group-name">${esc(g.name)}</span> <span class="group-count">${g.items.length}</span></button>
      <span class="group-actions">
        <button data-g="up" ${i === 0 ? 'disabled' : ''} title="グループを上へ">↑</button>
        <button data-g="down" ${i === n - 1 ? 'disabled' : ''} title="グループを下へ">↓</button>
        ${def ? '' : `<button data-g="rename">名前変更</button>
        <button data-g="del" ${g.items.length ? 'disabled title="ユニットが残っているグループは削除できません"' : ''}>削除</button>`}
      </span>
    </div>
    ${closed ? '' : `<div class="group-body">${body}</div>`}
  </section>`;
}

// 一覧全体。collapsed は閉じているグループの名前の Set
export function listHtml(units, groups = [DEFAULT_GROUP], collapsed = new Set()) {
  const view = groupView(units, groups);
  const empty = units.length ? '' : '<p style="color:var(--mu)">ユニットが未登録です。「＋ 追加」から登録してください。</p>';
  return empty + view.map((g, i) => groupHtml(g, i, view.length, collapsed)).join('');
}

// グループの ↑↓: name を隣(delta = -1 で上、1 で下)と入れ替えた新しい並び。
// 端のグループや、names に無い名前なら元のまま
export function moveGroup(names, name, delta) {
  const a = names.indexOf(name), b = a + delta;
  if (a < 0 || b < 0 || b >= names.length) return [...names];
  const out = [...names];
  [out[a], out[b]] = [out[b], out[a]];
  return out;
}

// ドラッグで落としたときの、新しい並び(ids)と所属が変わるユニット(groups: id → グループ名)。
// target は { id, after }(カードの前・後ろ)か { group }(グループの見出し・空のグループ = 末尾へ)。
// 何も変わらなければ null
export function dropMove(units, from, target) {
  const src = units.find(p => p.id === from);
  if (!src) return null;
  const ids = units.map(p => p.id);
  let group, out;
  if (target.group !== undefined) {
    group = target.group;
    out = ids.filter(i => i !== from);
    const last = out.findLastIndex(i => groupOf(units.find(p => p.id === i)) === group);
    out.splice(last < 0 ? out.length : last + 1, 0, from);
  } else {
    const to = units.find(p => p.id === target.id);
    if (!to || to.id === from) return null;
    group = groupOf(to);
    out = moveId(ids, from, to.id, target.after);
  }
  const groups = groupOf(src) === group ? {} : { [from]: group };
  if (!Object.keys(groups).length && out.every((id, i) => id === ids[i])) return null;
  return { ids: out, groups };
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
