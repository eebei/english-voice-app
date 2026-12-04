#!/usr/bin/env node
'use strict';
// Build 315：Monza実走（12/3）で定型返答へ誤って落ちた発話。サーバー側カード・画面側ルーターを直接通す。有料APIは使わない。
const cards = require('./engineer-card');
let pass = 0, fail = 0;
const check = (label, ok, detail) => {
  (ok ? console.log : console.error)((ok ? '✅ ' : '❌ ') + label + (ok || detail === undefined ? '' : '  -> ' + JSON.stringify(detail)));
  ok ? pass++ : fail++;
};
const race = { session_type: 'Race', damage_s: 0, player_class_position: 6, class_pos: 6, gap_ahead: 2.5, gap_behind: 5.8 };
const quali = { ...race, session_type: 'Lone Qualify' };
const go = (text, live = race) => cards.route(text, live, 'ja', { race: true, recentText: '' });
const topic = (text, live) => go(text, live)?.card.topic || null;

check('#6 予選の「暫定の順位」は今の順位', topic('暫定の順位わかる？', quali) === 'current_position', go('暫定の順位わかる？', quali));
check('レース中の「暫定の順位」は従来通り', topic('暫定の順位わかる？') === 'rejoin', topic('暫定の順位わかる？'));
check('ピット後の暫定順位は予選でも復帰予測', topic('ピット後の暫定順位は？', quali) === 'rejoin', topic('ピット後の暫定順位は？', quali));
for (const t of ['今ピート 入っても後方の集団に飲み込まれるよな。', 'ピット入ったら後ろの集団に埋まる？'])
  check(`#15 入った後の集団は復帰の話：${t.slice(0, 12)}`, topic(t) === 'rejoin', topic(t));
check('今の集団の質問は従来通り', topic('後ろの集団はどう？') === 'traffic_status', topic('後ろの集団はどう？'));
for (const t of ['50枚ぐらいの？あのアンダーとかあって何だったんだろう？', 'さっきのアンダー、原因は何？'])
  check(`#26 原因の問いに部品変更の定型を返さない：${t.slice(-10)}`, go(t) === null, go(t));
const setup = go('アンダーが強い。どうしたらいい？');
check('レース中の対策は走り方、部品変更を指示しない', setup?.card.topic === 'handling_setup_advice' && /進入/.test(setup.reply) && !/アンチロール|車高|1段/.test(setup.reply), setup);
const garage = go('アンダーが強い。どうしたらいい？', { ...race, session_type: 'Practice' });
check('練習ではセットの案を今まで通り出す', /アンチロールバー/.test(garage?.reply || ''), garage);
const under = go('なんだよ。これ アンダーばっか出やがって 本当に よ。この車。');
check('#23 アンダーの訴えはハンドリングの会話', under?.card.topic === 'handling_report' && /フロント/.test(under.reply), under);
const dmg = go('これどっか壊れてるだろ？フロントとかちょっと調べて。');
check('#24 損傷の相談に次の確かめ方を添える', /修理残り0\.0秒/.test(dmg?.reply || '') && /ピットで見よう/.test(dmg.reply), dmg);
const undercut = 'アンダーカットを警戒したためだね。 ところが やっぱり そのアンダーカット されちゃったね。その2台に。';
check('#27 されたアンダーカットの振り返りを今の戦略照会にしない', go(undercut) === null, go(undercut));
check('これからのアンダーカットの質問は従来通り', topic('アンダーカットされたらどうする？') !== null, go('アンダーカットされたらどうする？'));
const complaint = 'あとさ 後方から来る早い車の、そのギャップのリポートが全然なんだろう。ブラックボックスのタイム差と君が言う差が違うんだよ。';
check('#31 GAP報告への指摘を「確認できない」で打ち切らない', go(complaint) === null, go(complaint));
check('前との差の質問は従来通り', topic('LUNA、前との差を教えて欲しい') === 'position_gap', topic('LUNA、前との差を教えて欲しい'));

const exiting = go('さあ、ブレンドするよ。何番手か？', { ...race, on_pit_road: true, class_pos: 3, pit_exit_forecast: { available: true, likely: { position: 3 }, best: { position: 3 }, worst: { position: 3 } } });
check('#21 ピットロードにいる本人へ「今入ったら」の順位を返さない', exiting?.card.topic === 'rejoin' && /ピットロード/.test(exiting.reply) && !/今入る/.test(exiting.reply), exiting);
const onTrack = go('今入ったら復帰は何番手？', { ...race, on_pit_road: false, pit_exit_forecast: { available: true, likely: { position: 3 }, best: { position: 2 }, worst: { position: 5 } } });
check('コース上の復帰予測は従来通り', /今入る物理復帰P3/.test(onTrack?.reply || ''), onTrack);

// 画面側ルーター（読込はrendererと同じfile）。
const router = require('./desktop/local-intent-router.js');
const local = (text, extra = {}) => router.route({ text, lang: 'ja', live: race, ...extra });
check('#23 画面側もアンダーの訴えを「落ち着いて」で終えない', local('なんだよ。これ アンダーばっか出やがって 本当に よ。この車。')?.intent !== 'race_comment_ack', local('なんだよ。これ アンダーばっか出やがって 本当に よ。この車。'));
check('周りへの愚痴は従来通り', local('もうめちゃくちゃだな')?.intent === 'race_comment_ack', local('もうめちゃくちゃだな'));
check('#27 画面側も振り返りを戦略比較にしない', !/^strategy_/.test(local(undercut)?.intent || ''), local(undercut));

const retire = local('いや、もう このレース 諦めよう。リタイアするで 次のレースやろ。');
check('#4 やめると言い切った意思は聞き返さず受ける', retire?.intent === 'retire_ack' && /安全にピット/.test(retire.reply), retire);
for (const t of ['リタイアする？', 'リタイアしたくないんだよ', '前の車がリタイアするかな', 'あいつリタイアするよ',
  'まだリタイアする気はない', 'リタイアするわけないだろ', 'リタイアだけは避けたい', 'リタイアするくらいなら最後まで走る', '前の車がリタイアするよ',
  'リタイアするの', 'リタイアするか迷う', '絶対にリタイアするもんか', 'リタイアするなら今かな', 'このレースを諦めるのは早い', 'もうすぐ誰かリタイアするで', 'リタイアだと思ってた'])
  check(`#4 迷い・打ち消し・他車の話は受理しない：${t}`, local(t)?.intent !== 'retire_ack', local(t));

for (const t of ['リタイアするわ', 'リタイアする', 'もうリタイアするよ', 'このレースは諦めるわ。次いこう', 'もう無理だ、リタイアする', '今回はリタイアします', '俺はリタイアするで', "OK, I'm retiring."])
  check(`#4 本人の言い切りは受ける：${t}`, local(t)?.intent === 'retire_ack', local(t));

for (const t of ['タイヤを大事にして走るね', 'タイヤは気にして走るよ', 'レインにしてはグリップあるね', 'タイヤに気をつけて走るね', 'タイヤ交換してから調子悪い', 'タイヤの使い方を変えて走る', 'ドライにしても速いな'])
  check(`#1 走りの話はピット作業の頼みにしない：${t}`, local(t)?.intent !== 'pit_service_request_unsupported', local(t));
for (const t of ['レインタイヤに交換して', 'タイヤは4本とも交換して', 'レインにして', 'ウェットに替えて', 'ドライタイヤにして', 'ティアオフ外して', 'ファストリペアつけて', 'タイヤ、全部替えてくれ', 'Change the tyres.'])
  check(`#1 ピット作業の頼みは今まで通り：${t}`, local(t)?.intent === 'pit_service_request_unsupported', local(t));

// R-B315-6：タイヤ交換の報告・感想は会話へ（検査の8文と言い換え）。
for (const t of ['タイヤ交換してピット出たよ', 'タイヤ変えてみたけどいい感じ', 'タイヤ交換して良かった', 'タイヤ交換していた分遅れた',
  'タイヤ交換してくれてありがとう', 'レインに替えてみて正解だった', 'タイヤ変えてペース上がった', 'タイヤ交換して出たら前が空いてた',
  'タイヤ交換してくれた', 'タイヤ交換してもらって助かった', 'タイヤ交換してほしかった', 'タイヤ替えてよかったね', 'レインにしてよかった', 'レインにして正解だよ',
  'タイヤ交換して。ピット出たよ', 'タイヤは大事にしてね', 'タイヤ交換してくれてありがとうね', 'ティアオフ外してすっきりした', 'タイヤ交換してって言ったのに', 'タイヤ交換してくれるのかな', 'タイヤ交換して？',
  'The switch to wets paid off.', 'I did not change tyres.', 'Change of tyres was a good call.', 'Change the tyres?'])
  check(`#1 報告・感想はピット作業の頼みにしない：${t}`, local(t)?.intent !== 'pit_service_request_unsupported', local(t));
for (const t of ['レインタイヤに交換してください', 'タイヤ4本替えて', 'タイヤ交換してくれ', 'タイヤ交換してくれる？', 'レインに替えてもらえる？', 'タイヤ交換してほしい',
  'タイヤ交換してほしいな', 'タイヤ交換しておいて', 'タイヤ交換して、お願い', '次のピットでタイヤ交換してね', 'レインにしてよ。', 'タイヤ替えて、ルナ',
  'Please change the tyres.', 'Can you change the tires?', 'Fit new tyres at the next stop.'])
  check(`#1 依頼の言い方は固定の手順を答える：${t}`, local(t)?.intent === 'pit_service_request_unsupported', local(t));

const rain = local('るな、レイン タイヤに交換して。');
check('#1 タイヤ交換の頼みは端末内で、できないことと手順を答える', rain?.intent === 'pit_service_request_unsupported' && /ブラックボックス/.test(rain.reply), rain);
for (const t of ['タイヤ交換した方がいい？', 'ドライバー交代にして', 'タイヤの温度はどう？'])
  check(`#1 相談や別の頼みは取らない：${t}`, local(t)?.intent !== 'pit_service_request_unsupported', local(t));

console.log(`\n=== b315 monza cards: ${pass} passed, ${fail} failed ===`);
process.exit(fail ? 1 : 0);
