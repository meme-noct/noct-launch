// static/ui.js のテスト(`npm test`)。
// 各テストの先頭のコメントには、そのテストで守りたいこと(防ぎたい不具合・保ちたい仕様)を書く。
import assert from 'node:assert/strict';
import { describe, test } from 'node:test';

import {
  availability, cardHtml, copyName, dropMove, errorMessage, groupView, idFromName, esc, expandTemplate, fmtMem, fmtUp,
  linkify, listHtml, moveGroup, moveId, renameCheck, spark,
} from '../../src/noct_launch/static/ui.js';

const custom = (state, commands = {}, extra = {}) =>
  ({ id: 'vm', name: 'VM', kind: 'custom', state, busy: false, commands, ...extra });
const cli = (state, extra = {}) =>
  ({ id: 'app', name: 'App', kind: 'cli', state, command: 'C:\\app.exe', commands: null, ...extra });
const ALL = { start: 's', stop: 't' };

describe('availability', () => {
  test('CLI は実行中かどうかだけで決まる', () => {
    // CLI にはコマンドの有無による制限がない。実行中の二重起動と、止まっているものの停止を防ぐ
    assert.deepEqual(availability(cli('running')), { canStart: false, canStop: true, canRestart: true });
    for (const s of ['stopped', 'exited', 'crashed']) {
      assert.deepEqual(availability(cli(s)), { canStart: true, canStop: false, canRestart: false });
    }
  });

  test('カスタム型は操作の実行中(busy)なら何も押せない', () => {
    // サーバー側も操作中の別の操作を拒否する。押せてしまうとエラーが出るだけになる
    const a = availability(custom('running', { start: 's', stop: 't', restart: 'r' }, { busy: true }));
    assert.equal(a.canStart || a.canStop || a.canRestart, false);
  });

  test('カスタム型は「起動中」の待ちの間も停止できる', () => {
    // 起動コマンドが終わって実行中になるのを待っている間(busy でない)は、止められないと困る
    const a = availability(custom('starting', ALL));
    assert.equal(a.canStop, true);
    assert.equal(a.canStart, false);
  });

  test('状態コマンドなし(state が none)なら状態による制限はない', () => {
    // 状態が分からないユニットでも、起動・停止の両方を使えるようにする(手動で管理する運用)
    const a = availability(custom('none', ALL));
    assert.equal(a.canStart && a.canStop && a.canRestart, true);
  });

  test('コマンドが未設定の操作は使えず、未設定であることが分かる', () => {
    // サーバーは未設定の操作を拒否する。no* はボタンの説明(title)に使う
    const a = availability(custom('stopped', { stop: 't' }));
    assert.equal(a.canStart, false);
    assert.equal(a.noStart, true);
    assert.equal(a.noStop, false);
  });

  test('再起動は、再起動コマンドか、起動と停止の両方があるときだけ使える', () => {
    // サーバー側の begin と同じ規則。食い違うと、押せるのに失敗するボタンになる
    assert.equal(availability(custom('running', { restart: 'r' })).canRestart, true);
    assert.equal(availability(custom('running', ALL)).canRestart, true);
    assert.equal(availability(custom('running', { start: 's' })).noRestart, true);
    assert.equal(availability(custom('running', { stop: 't' })).noRestart, true);
  });
});

describe('cardHtml / listHtml', () => {
  test('外部由来のテキストはエスケープして埋め込む', () => {
    // 名前・コマンド・状態コマンドの出力・エラーに HTML が入っていても、スクリプトとして動かさない
    const evil = '<img src=x onerror=alert(1)>';
    const html = cardHtml(custom('running', ALL, { name: evil, detail: evil, error: evil }))
      + cardHtml(cli('stopped', { name: evil, command: evil }));
    assert.ok(!html.includes('<img'));
    assert.ok(html.includes('&lt;img'));
  });

  test('ボタンの使える・使えないが availability と一致する', () => {
    // 判定と描画をつなぐ部分の取り違え(start と stop の入れ替わりなど)を防ぐ
    const html = cardHtml(cli('running'));
    assert.match(html, /data-a="start" disabled/);
    assert.doesNotMatch(html, /data-a="stop" disabled/);
  });

  test('カスタム型はメトリクスコマンドがあるときだけモニタのチェックボックスを出す', () => {
    // メトリクスコマンドのないユニットでモニタを有効にしても、何も取れない
    assert.match(cardHtml(custom('running', { metrics: 'x' })), /data-a="monitor"/);
    assert.doesNotMatch(cardHtml(custom('running', ALL)), /data-a="monitor"/);
  });

  test('状態コマンドなし(state が none)のカスタム型にはバッジを出さない', () => {
    // 状態が分からないのに「不明」などと出すと、異常があるように見える
    assert.doesNotMatch(cardHtml(custom('none', ALL)), /class="badge/);
  });

  test('ユニットがなければ登録を促す案内を出す', () => {
    // 初回起動時に空の画面だけが出て、何をすればよいか分からなくならないように
    assert.match(listHtml([]), /「＋ 追加」から登録/);
  });
});

describe('expandTemplate', () => {
  const tpl = {
    placeholders: [
      { name: 'vm', required: true, pattern: '^[A-Za-z0-9_-]+$', error: 'VM 名は英数字で' },
      { name: 'opt', required: false, pattern: '^-' },
    ],
    commands: { start: 'start {{vm}} {{opt}}', status: 'docker inspect -f {{.State.Status}} {{vm}}' },
  };

  test('宣言した名前だけを置き換え、他の {{...}} はそのまま残す', () => {
    // docker の Go テンプレート({{.State.Status}})などを壊さない
    const c = expandTemplate(tpl, { vm: 'dev', opt: '-x' });
    assert.equal(c.start, 'start dev -x');
    assert.equal(c.status, 'docker inspect -f {{.State.Status}} dev');
  });

  test('入力値の前後の空白は取り除き、すべてのコマンドの欄を返す', () => {
    // コピー&ペーストで入った空白がコマンドに混ざらないように。欄が欠けると適用時に undefined が入る
    const c = expandTemplate(tpl, { vm: '  dev  ' });
    assert.equal(c.start, 'start dev ');
    assert.deepEqual(Object.keys(c), ['start', 'stop', 'restart', 'status', 'metrics', 'terminal', 'log']);
    assert.equal(c.stop, '');
  });

  test('必須の値が空なら Error', () => {
    // 空のままコマンドに埋め込むと、意図しない引数の並びになる
    assert.throws(() => expandTemplate(tpl, { vm: ' ' }), /「vm」を入力してください/);
  });

  test('pattern に合わない値は Error(テンプレートの error 文を使う)', () => {
    // 値はコマンド文字列に埋め込むので、引用符などで別のコマンドにならないよう制限する
    assert.throws(() => expandTemplate(tpl, { vm: 'a" & calc' }), /VM 名は英数字で/);
  });

  test('任意の値が空なら pattern は確かめない', () => {
    // 省略できる値を空にしただけで、pattern 違反として適用できなくならないように
    assert.doesNotThrow(() => expandTemplate(tpl, { vm: 'dev', opt: '' }));
  });

  test('pattern が正規表現として不正なら、その旨の Error', () => {
    // テンプレートの書き間違いを、利用者の入力ミスと区別して伝える
    const bad = { placeholders: [{ name: 'x', pattern: '(' }], commands: {} };
    assert.throws(() => expandTemplate(bad, { x: 'a' }), /pattern が正規表現として不正/);
  });
});

describe('renameCheck', () => {
  test('実行中・操作中と分かる状態では ID を変更させない', () => {
    // 実行中の子がログファイルを開いたままなので、改名するとユニットログが食い違う(サーバーも拒否する)
    for (const s of ['running', 'starting', 'stopping', 'restarting']) {
      assert.equal(renameCheck(custom(s)).blocked, true, s);
    }
    assert.equal(renameCheck(custom('stopped', {}, { busy: true })).blocked, true);
    assert.equal(renameCheck(cli('stopped')).blocked, false);
  });

  test('状態が分からないカスタム型は、拒否せず確認で注意を促す', () => {
    // 実行中かどうか確かめられないユニットの ID を、二度と変えられなくしないように
    for (const s of ['unknown', 'none']) {
      assert.deepEqual(renameCheck(custom(s)), { blocked: false, unsure: true });
    }
    assert.equal(renameCheck(cli('stopped')).unsure, false);
  });
});

describe('複製', () => {
  test('カードに複製ボタンがあり、複製の名前は元と区別できる', () => {
    // 複製したユニットが一覧で元と同じ名前になり、どちらか分からなくなるのを防ぐ
    assert.match(cardHtml(cli('stopped')), /data-a="copy"/);
    assert.notEqual(copyName('App'), 'App');
    assert.ok(copyName('App').startsWith('App'));
  });
});

describe('idFromName', () => {
  test('名前から ID の書式に合う候補を作る', () => {
    // ID 欄の自動入力が、サーバーに弾かれる ID(大文字・日本語・先頭の -・33文字以上)を入れないようにする
    assert.equal(idFromName('Hoge-Fuga'), 'hoge-fuga');
    assert.equal(idFromName('クラウド９'), '9');
    assert.equal(idFromName('何か。'), '');
    assert.equal(idFromName('-a b'), 'a-b');
    assert.equal(idFromName('  My  App  '), 'my-app');  // 前後の空白は捨て、途中の空白は「-」1つ
    assert.equal(idFromName('a'.repeat(40)).length, 32);
  });
});

describe('moveId', () => {
  test('落とした先の前・後ろに入れる', () => {
    // ドラッグで並べ替えたとおりの順序をサーバーに送る
    assert.deepEqual(moveId(['a', 'b', 'c'], 'a', 'c', true), ['b', 'c', 'a']);
    assert.deepEqual(moveId(['a', 'b', 'c'], 'c', 'a', false), ['c', 'a', 'b']);
    assert.deepEqual(moveId(['a', 'b', 'c'], 'a', 'b', false), ['a', 'b', 'c']);
  });

  test('落とした先が見つからなければ並びを変えない', () => {
    // ドラッグ中にユニットが消えた場合などに、ユニットを失ったり重複させたりしない
    assert.deepEqual(moveId(['a', 'b'], 'a', 'zz', true), ['a', 'b']);
    assert.deepEqual(moveId(['a', 'b'], 'a', 'a', true), ['a', 'b']);
  });
});

describe('グループ', () => {
  const p = (id, group) => cli('stopped', { id, name: id, group });

  test('groupView はグループの並びに従い、空のグループ(Default を含む)も出す', () => {
    // 空のグループの見出しは、ドラッグでユニットを移す先になる。空の Default を隠すと、
    // ユニットをドラッグで Default に戻せなくなる
    const v = groupView([p('a', 'ops'), p('b', 'Default')], ['dev', 'Default', 'ops']);
    assert.deepEqual(v.map(g => [g.name, g.items.map(x => x.id)]), [['dev', []], ['Default', ['b']], ['ops', ['a']]]);
    assert.deepEqual(groupView([p('a', 'ops')], ['Default', 'ops']).map(g => g.name), ['Default', 'ops']);
  });

  test('groupView は一覧に無いグループや group のないユニットも取りこぼさない', () => {
    // グループの一覧とユニットの取得の行き違いなどで、ユニットが画面から消えないように
    const v = groupView([p('a', 'new'), cli('stopped', { id: 'b' })], ['Default']);
    assert.deepEqual(v.map(g => [g.name, g.items.map(x => x.id)]), [['Default', ['b']], ['new', ['a']]]);
  });

  test('listHtml は閉じたグループのユニットを描かず、Default には名前変更・削除を出さない', () => {
    // 閉じたグループのカードが見えたままにならないように。Default の変更はサーバーも拒否する
    const html = listHtml([p('a', 'ops'), p('b', 'Default')], ['Default', 'ops'], new Set(['ops']));
    assert.doesNotMatch(html, /data-id="a"/);
    assert.match(html, /data-id="b"/);
    const def = html.split('data-group="ops"')[0];
    assert.doesNotMatch(def, /data-g="rename"|data-g="del"/);
    assert.match(html.split('data-group="ops"')[1], /data-g="rename"/);
  });

  test('listHtml はユニットが残っているグループの削除ボタンを使えなくする', () => {
    // サーバーはユニットの残ったグループの削除を拒否する。押せても失敗するだけになる
    const html = listHtml([p('a', 'ops')], ['ops', 'empty']);
    assert.match(html.split('data-group="empty"')[0], /data-g="del" disabled/);
    assert.doesNotMatch(html.split('data-group="empty"')[1], /data-g="del" disabled/);
  });

  test('listHtml はグループ名をエスケープする', () => {
    // グループ名は利用者が自由に付けるので、HTML として解釈させない
    assert.ok(!listHtml([p('a', '<b>"x')], ['Default']).includes('<b>"x'));
  });

  test('moveGroup は隣と入れ替え、端や未知の名前では並びを変えない', () => {
    // ↑↓でグループが消えたり重複したりしないように(端のボタンは使えなくしているが、念のため)
    const names = ['dev', 'Default', 'ops'];
    assert.deepEqual(moveGroup(names, 'ops', -1), ['dev', 'ops', 'Default']);
    assert.deepEqual(moveGroup(names, 'dev', 1), ['Default', 'dev', 'ops']);
    assert.deepEqual(moveGroup(names, 'dev', -1), names);
    assert.deepEqual(moveGroup(names, 'ops', 1), names);
    assert.deepEqual(moveGroup(names, 'zz', 1), names);
  });

  const list = [p('a', 'dev'), p('b', 'dev'), p('c', 'ops')];

  test('dropMove: カードの前後に落とすと、そのカードのグループに入る', () => {
    // 別のグループのカードの間に落としたら、見た目どおりそのグループのユニットになる
    assert.deepEqual(dropMove(list, 'a', { id: 'c', after: false }), { ids: ['b', 'a', 'c'], groups: { a: 'ops' } });
    assert.deepEqual(dropMove(list, 'b', { id: 'a', after: false }), { ids: ['b', 'a', 'c'], groups: {} });
  });

  test('dropMove: グループの見出しに落とすと、そのグループの末尾に入る', () => {
    // 閉じているグループや空のグループにも移せるように
    assert.deepEqual(dropMove(list, 'c', { group: 'dev' }), { ids: ['a', 'b', 'c'], groups: { c: 'dev' } });
    assert.deepEqual(dropMove(list, 'a', { group: 'empty' }), { ids: ['b', 'c', 'a'], groups: { a: 'empty' } });
  });

  test('dropMove: 何も変わらない・落とす先が無いときは null', () => {
    // 無駄な保存や、ユニットを失う並べ替えをしない
    assert.equal(dropMove(list, 'a', { id: 'a', after: true }), null);
    assert.equal(dropMove(list, 'b', { group: 'dev' }), null);
    assert.equal(dropMove(list, 'a', { id: 'zz', after: true }), null);
    assert.equal(dropMove(list, 'zz', { group: 'dev' }), null);
  });
});

describe('表示用の小さな関数', () => {
  test('linkify は http(s) だけをリンクにし、末尾の句読点を含めない', () => {
    // ログ中の javascript: などをリンクにしない。文末の「。」や「)」で URL が壊れないように
    assert.equal(linkify('see https://x.test/a).'),
      'see <a href="https://x.test/a" target="_blank" rel="noopener noreferrer">https://x.test/a</a>).');
    assert.equal(linkify('javascript:alert(1)'), 'javascript:alert(1)');
    assert.equal(linkify('<b>'), '&lt;b&gt;');
  });

  test('esc は属性値に入れても壊れない', () => {
    // data-id や title の属性値から抜け出せないように、引用符もエスケープする
    assert.equal(esc(`"'<>&`), '&quot;&#39;&lt;&gt;&amp;');
  });

  test('errorMessage は入力の検証エラー(422)を読める文にする', () => {
    // pydantic のエラーの配列をそのまま出すと、利用者には読めない
    assert.equal(errorMessage([{ msg: 'Value error, ID が不正です' }, { msg: 'x' }]), 'ID が不正です / x');
    assert.equal(errorMessage('busy'), 'busy');
    assert.equal(errorMessage({ a: 1 }), '{"a":1}');
  });

  test('fmtMem / fmtUp の単位の切り替え', () => {
    // 桁の境目で表示が崩れない(0 GB や 60s などにならない)ように
    assert.equal(fmtMem(2 ** 30), '1.00 GB');
    assert.equal(fmtMem(2 ** 30 - 1), '1024.0 MB');
    assert.equal(fmtUp(59.9), '59s');
    assert.equal(fmtUp(60), '1m0s');
    assert.equal(fmtUp(3600 + 61), '1h1m');
  });

  test('spark は値が2つ未満なら空のグラフ、すべて 0 でも壊れない', () => {
    // 起動直後(履歴が1件)や、CPU が 0% のままのときに NaN の座標を出さない
    assert.equal(spark([1]), '<svg class="spark"></svg>');
    assert.doesNotMatch(spark([0, 0, 0]), /NaN/);
  });
});
