// UI の DOM の配線と描画。DOM に触らないロジックは ui.js(そちらはテストがある)。
import { CMD_KEYS, copyName, errorMessage, esc, expandTemplate, idFromName, linkify, listHtml, moveId, renameCheck } from './ui.js';

const $ = s => document.querySelector(s);
let programs = [], editingId = null, logId = null;

async function api(method, url, body) {
  const r = await fetch(url, { method, headers: body ? {'Content-Type':'application/json'} : {}, body: body ? JSON.stringify(body) : undefined });
  // ランチャーを再起動するとトークンが変わり、以前の Cookie は無効になる
  if (r.status === 401) throw new Error('認証が切れました。トレイの「UIを開く」か、コンソールに表示された URL から開き直してください');
  if (!r.ok) {
    let d = r.statusText; try { d = (await r.json()).detail ?? d; } catch {}
    throw new Error(errorMessage(d));
  }
  return r.status === 204 ? null : r.headers.get('content-type')?.includes('json') ? r.json() : r.text();
}

function render() {
  $('#list').innerHTML = listHtml(programs);
}

async function refresh() {
  try {
    programs = await api('GET', '/api/programs'); $('#err').textContent = '';
    if (!dragId) render();  // ドラッグ中に DOM を作り直すとドラッグが中断されるので止める
  }
  catch (e) { $('#err').textContent = 'サーバーに接続できません: ' + e.message; }
  if (logId && $('#log').open) loadLog();
}

// 一覧からの操作(fn は API の呼び出し)を実行し、結果を #err に出して一覧を更新する
async function act(fn) {
  try { await fn(); $('#err').textContent = ''; }
  catch (e) { $('#err').textContent = e.message; }
  refresh();
}

let logText = null;
async function loadLog() {
  const el = $('#logbody'), text = await api('GET', `/api/programs/${logId}/log`) || '(ログなし)';
  // 変化がないときは DOM を触らない(テキスト選択・リンクのクリックが2秒ごとに壊れるため)
  if (text === logText) return;
  logText = text;
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  el.innerHTML = linkify(text);
  if (atBottom) el.scrollTop = el.scrollHeight;
}

// copy が true なら、選択項目 p の設定を初期値にした「追加」として開く(ID は空にして利用者に決めてもらう)
function openEdit(p, copy = false) {
  editingId = copy ? null : p?.id ?? null;
  $('#edit-title').textContent = copy ? '複製' : p ? '編集' : '追加';
  const f = $('#form');
  f.name.value = copy ? copyName(p.name) : p?.name ?? ''; f.command.value = p?.command ?? ''; f.cwd.value = p?.cwd ?? ''; f.url.value = p?.url ?? '';
  // ID は自動で決めない(後から変えにくいので、利用者が必ず決める)
  f.prog_id.value = copy ? '' : p?.id ?? ''; $('#id-note').hidden = !p || copy; $('#edit-err').textContent = '';
  f.kind.value = p?.kind ?? 'cli';
  for (const k of CMD_KEYS) f['c_' + k].value = p?.commands?.[k] ?? '';
  loadTemplates();
  showKind();
  $('#edit').showModal();
}

// 種類に応じて入力欄を切り替える。隠れた欄の required が送信を妨げないよう付け外しする
function showKind() {
  const f = $('#form'), custom = f.kind.value === 'custom';
  $('#cli-fields').hidden = custom; $('#custom-fields').hidden = !custom;
  f.command.required = !custom;  // カスタム型のコマンドはどれも任意(1つ以上は、保存時にサーバーが確かめる)
}
$('#form').addEventListener('change', ev => { if (ev.target.name === 'kind') showKind(); });

// ---- テンプレート(入力補助。どれを使ったかは保存しない) ----
// 定義は既定と data/custom-templates.toml(docs/custom-templates.md)。編集ダイアログを開くたびに取得する。
let templates = [];
async function loadTemplates() {
  let warnings = [];
  try { ({ templates, warnings } = await api('GET', '/api/templates')); }
  catch (e) { templates = []; warnings = ['テンプレートを取得できません: ' + e.message]; }
  $('#tpl').innerHTML = '<option value="">テンプレートを選ぶ…</option>'
    + templates.map((t, i) => `<option value="${i}">${esc(t.label)}</option>`).join('');
  $('#tpl-warn').textContent = warnings.join('\n'); $('#tpl-warn').hidden = !warnings.length;
  showTemplate();
}
function showTemplate() {
  const t = templates[$('#tpl').value];
  const box = $('#tpl-fields'); box.replaceChildren();
  for (const ph of t?.placeholders ?? []) {
    const label = document.createElement('label'); label.textContent = ph.label;
    const input = document.createElement('input');
    input.dataset.name = ph.name; input.value = ph.default ?? ''; input.placeholder = ph.example ?? '';
    box.append(label, input);
  }
  $('#tpl-row').hidden = !t;
}
$('#tpl').onchange = showTemplate;
$('#tpl-apply').onclick = () => {
  const f = $('#form');
  const vals = Object.fromEntries([...$('#tpl-fields').querySelectorAll('input')].map(i => [i.dataset.name, i.value]));
  try {
    const cmds = expandTemplate(templates[$('#tpl').value], vals);
    if (CMD_KEYS.some(k => f['c_' + k].value.trim()) && !confirm('入力済みの各欄を、テンプレートの値で置き換えますか?')) return;
    for (const k of CMD_KEYS) f['c_' + k].value = cmds[k];
  } catch (e) { alert(e.message); }
};

// ID 欄に移ったとき、未入力なら名前から候補を入れる(入力済みは触らない)
$('#form').prog_id.addEventListener('focus', ev => {
  if (!ev.target.value) ev.target.value = idFromName($('#form').name.value);
});

$('#add').onclick = () => openEdit(null);
$('#edit-cancel').onclick = () => $('#edit').close('cancel');
$('#log-close').onclick = () => { logId = null; $('#log').close(); };
// ID の変更の確認。変更してよければ true。実行中(と分かる)なら止めてもらう
function confirmRename(oldId, newId) {
  const { blocked, unsure } = renameCheck(programs.find(x => x.id === oldId));
  if (blocked) {
    $('#edit-err').textContent = '実行中は ID を変更できません。停止してから、もう一度保存してください';
    return false;
  }
  return confirm((unsure ? '【実行中かどうかを確認できません】実行中の場合は、先に停止してから変更してください。\n\n' : '')
    + `ID を「${oldId}」から「${newId}」に変更しますか?\n\n`
    + 'ログファイルの名前も変更します。外部のスクリプトなどで ID やログファイル名が参照されている場合は、動作しなくなる可能性があります。');
}

$('#form').addEventListener('submit', async ev => {
  ev.preventDefault();  // 失敗したときに入力を失わないよう、成功したときだけ閉じる
  if (ev.submitter?.value !== 'ok') return;
  const f = ev.target;
  const kind = f.kind.value;
  const body = { id: f.prog_id.value, name: f.name.value, kind, url: f.url.value };
  if (kind === 'custom') body.commands = Object.fromEntries(CMD_KEYS.map(k => [k, f['c_' + k].value]));
  else { body.command = f.command.value; body.cwd = f.cwd.value; }
  $('#edit-err').textContent = '';
  if (editingId && body.id !== editingId && !confirmRename(editingId, body.id)) return;
  try {
    await (editingId ? api('PUT', `/api/programs/${editingId}`, body) : api('POST', '/api/programs', body));
    $('#edit').close('ok');
  } catch (e) { $('#edit-err').textContent = e.message; }
  refresh();
});

// 統計のモニタのチェックボックス(カスタム型)
$('#list').addEventListener('change', ev => {
  const box = ev.target.closest('input[data-a="monitor"]'); if (!box) return;
  act(() => api('PUT', `/api/programs/${box.closest('.card').dataset.id}/monitor`, { enabled: box.checked }));
});

$('#list').addEventListener('click', ev => {
  const b = ev.target.closest('button[data-a]'); if (!b) return;
  const id = b.closest('.card').dataset.id, a = b.dataset.a, p = programs.find(x => x.id === id);
  if (a === 'edit') return openEdit(p);
  if (a === 'copy') return openEdit(p, true);
  if (a === 'log') { logId = id; logText = null; $('#log-title').textContent = p.name; $('#log').showModal(); return loadLog(); }
  if (a === 'del') {
    const note = p.kind === 'custom' ? '登録だけを消し、仮想環境は停止しません' : '実行中なら停止します';
    if (!confirm(`「${p.name}」を削除しますか?(${note})`)) return;
    return act(() => api('DELETE', `/api/programs/${id}`));
  }
  if (a.startsWith('open-')) return act(() => api('POST', `/api/programs/${id}/${a}`));
  const label = { start: '起動', stop: '停止', restart: '再起動' }[a];
  if (label && $('#confirm-ops').checked && !confirm(`「${p.name}」を${label}しますか?`)) return;
  b.disabled = true;
  act(() => api('POST', `/api/programs/${id}/${a}`));
});

// ---- ドラッグで並べ替え(つまみ「⠿」を掴んでカードの上半分/下半分に落とす) ----
let dragId = null, drop = null;
const clearMarks = () => document.querySelectorAll('.card').forEach(c => c.classList.remove('dragging', 'drop-before', 'drop-after'));

$('#list').addEventListener('dragstart', ev => {
  const card = ev.target.closest?.('.handle')?.closest('.card');
  if (!card) return;
  dragId = card.dataset.id; drop = null;
  ev.dataTransfer.effectAllowed = 'move';
  ev.dataTransfer.setData('text/plain', dragId);
  ev.dataTransfer.setDragImage(card, 16, 16);
  setTimeout(() => card.classList.add('dragging'));  // 同期で変えるとブラウザによってドラッグが即中断される
});
$('#list').addEventListener('dragover', ev => {
  const card = ev.target.closest('.card');
  if (!dragId || !card) return;
  ev.preventDefault();
  const r = card.getBoundingClientRect();
  drop = { id: card.dataset.id, after: ev.clientY > r.top + r.height / 2 };
  clearMarks(); document.querySelector(`.card[data-id="${dragId}"]`)?.classList.add('dragging');
  if (drop.id !== dragId) card.classList.add(drop.after ? 'drop-after' : 'drop-before');
});
$('#list').addEventListener('drop', ev => {
  ev.preventDefault();
  const d = drop, from = dragId;
  dragId = null; drop = null; clearMarks();
  if (!d || d.id === from) return;
  const ids = moveId(programs.map(p => p.id), from, d.id, d.after);
  programs.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id)); render();  // 先に見た目を更新
  act(() => api('PUT', '/api/programs/order', { ids }));
});
$('#list').addEventListener('dragend', () => { dragId = null; drop = null; clearMarks(); });

refresh(); setInterval(refresh, 2000);
