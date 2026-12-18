'use strict';
// 317：車番を指定した他車の「直近周（タイム・秒台）／平均（母数つき）／クラス順位」を、全車snapshotだけから決定論で答える。
//   ・車番→現sessionのcar（snapshot内のゼッケン）に解決する。いない・退出中・未取得は、その旨を言い、数を作らない。
//   ・直近周は「確定した周(lc)とそのタイム(ll)」に固定する。周回中の再受信や無関係なGAP／燃料更新で値は変わらず、次の周を完了した時だけ更新する。
//   ・平均は、この端末が実際に見届けた完了周だけで作る。母数（周数）を必ず添え、2周未満では平均を作らない。見ていない周は補わない。
//   ・現session（race_instance_id+session_num+epoch）が変わったら履歴を捨てる。呼び出し側が渡す「採用済み・同session・新しい」snapshotだけを信じる。
//   ・LLMには回さない（数は全てsnapshot由来）。
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.PitwallCarLookup = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  const isNum = v => typeof v === 'number' && Number.isFinite(v);
  const isInt = v => Number.isInteger(v);
  const toHalf = s => String(s || '').replace(/[０-９]/g, d => String.fromCharCode(d.charCodeAt(0) - 0xFEE0)).replace(/＃/g, '#');

  // 質問の読み取り：車番（#15／15番／15号車）と話題。「3番手」「2番目」は順位であって車番ではない。
  const CAR_RE = /(?:#\s*(\d{1,4}))|(?:(?<![\d.])(\d{1,4})\s*(?:号車|番(?![手目地線台後前]|コーナー|カーブ|ターン|ゲート|ポスト|ピット|ガレージ|グリッド|ストレート|シケイン)))/;
  function parse(raw, lastTopic) {
    const text = toHalf(raw).trim();
    if (!text) return null;
    const m = text.match(CAR_RE);
    if (!m) return null;
    const no = m[1] || m[2];
    if (/もし|仮に|たとえ|万が一/.test(text)) return null;
    // 本物の異議・訂正（「15番のあのラップ、さっきの違うよ」）は問い合わせにせず、従来の異議の経路へ
    if (/違う|ちがう|違って|間違|まちがい|おかしい|嘘|うそ|訂正|取り消|取消/.test(text)) return null;
    // 直近周・平均・クラス順位以外の量（ベスト／ファステスト／予選／ラップ数／差）は答えられないので、問い合わせにしない（従来の経路へ）
    if (/ベスト|ファステスト|最速|自己ベ|予選|ラップ数|周回数|何周|周数|差|ギャップ|gap|best|fastest|qualif|delta|diff/i.test(text)) return null;
    let topic = null;
    if (/平均|アベレージ|average/i.test(text)) topic = 'avg';
    else if (/クラス.{0,4}(?:何位|順位|ポジション)|何位|順位|ポジション|何番手|何番(?!目|号)|position/i.test(text)) topic = 'class_pos';
    else if (/何\s*秒\s*台/.test(text)) topic = 'pace_band';
    else if (/ラップ|周回タイム|タイム|last lap|lap time/i.test(text)) topic = 'last';   // 「さっきの〜」だけでは話題にしない（ピット報告などの発言を奪わない）
    // 質問・依頼の形だけ受ける（「13番はさっきのピットでタイヤ交換したよ」のような報告は会話へ）
    const asks = /[?？]|教えて|ください|くれ|知りたい|いくつ|どう|どの(?:くらい|ぐらい)|わかる|分かる|何|か[。!！\s]*$|\bwhat\b|\bhow\b|\btell\b/i.test(text);
    if (topic && !asks) return null;
    if (!topic) {
      // 追質問：「じゃあ44番は？」だけ。直前に答えた話題を引き継ぐ。
      const bare = text.replace(CAR_RE, '').replace(/[?？。!！\s]|じゃあ|では|それなら|次は|あと|は|の|も/g, '');
      if (lastTopic && bare === '') topic = lastTopic; else return null;
    }
    // 自車との比較（「俺より遅い？」。STTの誤認識「お料理タイム遅い」でも、遅い／速いの語があれば比較として扱う）
    const compare = topic === 'last' || topic === 'avg' ? /遅い|遅く|速い|速く|早い|より|比べ|slower|faster|than/i.test(text) : false;
    return { no, topic, compare };
  }

  function fmtLap(s) {
    const t = Math.round(s * 10) / 10, m = Math.floor(t / 60), sec = t - m * 60;
    return m + ':' + (sec < 10 ? '0' : '') + sec.toFixed(1);
  }

  function create() {
    const st = { identity: null, cars: new Map(), lastTopic: null, updated: 0 };
    const idOf = s => [s.race_instance_id, s.session_num, s.bridge_process_epoch].join('|');
    function update(snap) {
      if (!snap || !Array.isArray(snap.cars)) return;
      const id = idOf(snap);
      if (st.identity !== id) { st.identity = id; st.cars = new Map(); st.lastTopic = null; }
      for (const c of snap.cars) {
        if (!c || c.r !== 'car' || c.st !== 'ok' || !isInt(c.lc) || c.lc < 1 || !isNum(c.ll) || c.ll <= 0) continue;
        let rec = st.cars.get(c.i);
        if (rec && rec.no !== c.no) { rec = null; }   // 同じidxに別のゼッケン：別の車として最初から
        if (!rec) { rec = { no: c.no, laps: new Map(), last: null }; st.cars.set(c.i, rec); }
        if (rec.last && c.lc <= rec.last.lc) continue;                       // 同じ周の再受信・逆戻りは無視（固定）
        if (rec.last && c.ll === rec.last.ll) continue;                      // 周カウンタだけ進み、タイムがまだ前の周のまま：次の受信を待つ
        rec.laps.set(c.lc, c.ll); rec.last = { lc: c.lc, ll: c.ll };
      }
      st.updated++;
    }
    function find(snap, no) {
      const exact = snap.cars.filter(c => c && c.r === 'car' && String(c.no) === no);
      if (exact.length) return exact;
      return snap.cars.filter(c => c && c.r === 'car' && c.no !== null && /^\d+$/.test(String(c.no)) && Number(c.no) === Number(no));
    }
    // snap：呼び出し側が「採用済み・同session・新しい」と確かめたsnapshot（無ければ null）
    function answer(rawText, lang, snap) {
      const ja = lang !== 'en';
      const q = parse(rawText, st.lastTopic);
      if (!q) return { handled: false };
      const done = (reply, topic) => { if (topic) st.lastTopic = topic; return { handled: true, intent: 'car_lookup', reply }; };
      if (!snap || !Array.isArray(snap.cars))
        return done(ja ? '全車の情報が今は取得できない。' : 'The field data is unavailable right now.', null);
      if (idOf(snap) !== st.identity) update(snap);   // 別のrace/session/epoch：履歴を捨てて、そのsnapshotから始める
      const hits = find(snap, q.no);
      if (!hits.length) return done(ja ? `${q.no}番は今のセッションで見つからない。` : `Car ${q.no} is not in this session.`, q.topic);
      if (hits.length > 1) return done(ja ? `${q.no}番が複数いて、どの車か決められない。` : `More than one car ${q.no}; cannot tell which.`, q.topic);
      const c = hits[0];
      const isOwn = isInt(snap.player_car_idx) && c.i === snap.player_car_idx;
      const label = isOwn ? (ja ? `自車（${q.no}番）` : `Our car (${q.no})`) : (ja ? `${q.no}番` : `Car ${q.no}`);
      if (c.st === 'out') return done(ja ? `${label}は今走っていない（退出中）。` : `${label} is not on track (departed).`, q.topic);
      if (c.st !== 'ok') return done(ja ? `${label}は今観測できていない。` : `${label} is not observed right now.`, q.topic);
      if (q.topic === 'class_pos') {
        return done(isInt(c.cp) && c.cp > 0
          ? (ja ? `${label}はクラスP${c.cp}。` : `${label} is P${c.cp} in class.`)
          : (ja ? `${label}のクラス順位は取得できない。` : `Class position of ${label} is unavailable.`), q.topic);
      }
      const rec = st.cars.get(c.i);
      if (!rec || rec.no !== c.no || !rec.last) {
        return done(ja ? `${label}のラップタイムはまだ取得できない。` : `Lap time for ${label} is not available yet.`, q.topic);
      }
      // 自車との比較：両方に確定周のタイムがある時だけ。片方でも無ければ比較は言わない（作らない）
      const own = isInt(snap.player_car_idx) && snap.player_car_idx !== c.i ? st.cars.get(snap.player_car_idx) : null;
      const cmp = (mine, theirs) => {
        if (!q.compare || isOwn) return '';   // 自車を指す車番に「自車との比較」は無い
        if (!mine || !theirs) return ja ? '自車との比較は、自車の確定ラップが取れていないので言えない。' : 'I cannot compare with our car yet; our last lap is not available.';
        const d = Math.round((theirs - mine) * 10) / 10;
        if (d === 0) return ja ? `自車（${fmtLap(mine)}）とほぼ同じ。` : `About the same as ours (${fmtLap(mine)}).`;
        return ja ? `自車（${fmtLap(mine)}）より${Math.abs(d).toFixed(1)}秒${d > 0 ? '遅い' : '速い'}。` : `${Math.abs(d).toFixed(1)}s ${d > 0 ? 'slower' : 'faster'} than ours (${fmtLap(mine)}).`;
      };
      if (q.topic === 'pace_band') {
        const whole = Math.floor(rec.last.ll);
        const minutes = Math.floor(whole / 60);
        const seconds = whole % 60;
        const band = (minutes ? minutes + '分' : '') + seconds + '秒台';
        return done(ja ? `${label}の直近は${band}。${rec.last.lc}周完了時点。`
          : `${label}: last lap ${fmtLap(rec.last.ll)}, as of lap ${rec.last.lc} completed.`, q.topic);
      }
      if (q.topic === 'last') {
        const tail = cmp(own && own.last ? own.last.ll : null, rec.last.ll);
        return done(ja ? `${label}の直近は${fmtLap(rec.last.ll)}。${rec.last.lc}周完了時点。${tail}` : `${label}: last lap ${fmtLap(rec.last.ll)}, as of lap ${rec.last.lc} completed. ${tail}`.trim(), q.topic);
      }
      const n = rec.laps.size;
      if (n < 2) return done(ja ? `${label}の平均はまだ出せない。観測できたのは${n}周だけ。` : `Average for ${label} is not available yet; only ${n} lap observed.`, q.topic);
      let sum = 0; for (const v of rec.laps.values()) sum += v;
      let ownAvg = null;
      if (own && own.laps.size >= 2) { let t = 0; for (const v of own.laps.values()) t += v; ownAvg = t / own.laps.size; }
      const tailAvg = q.compare ? cmp(ownAvg, sum / n) : '';
      return done(ja ? `${label}の平均は${fmtLap(sum / n)}。観測した${n}周分。${tailAvg}` : `${label} averages ${fmtLap(sum / n)} over ${n} observed laps. ${tailAvg}`.trim(), q.topic);
    }
    return { update, answer, _state: st };
  }
  // 317（Owner指定）：走行中の車両・接近の会話で、Google STTが返す GDP／gdp／ジーディーピー は、正規名 GTP の表記揺れとして扱う。
  //   車両・接近・クラスの話の手がかりが無い文（「GDPが成長した」など）は変えない。原文は呼び出し側が診断ログへ残す。
  const VEHICLE_CUE = /後ろ|後方|前|来て|来る|来た|接近|詰め|近づ|抜|追|車|クラス|台|秒|以内|近い|速い|譲|ミラー|ライン|ピット|class|behind|ahead|\bcars?\b|\bgap\b|closing|faster/i;
  const NOT_VEHICLE = /経済|国内総生産|成長率|景気|ドル|円安|円高|インフレ|economy|inflation/i;
  function normalizeClassWords(raw) {
    const text = String(raw == null ? '' : raw);
    if (!VEHICLE_CUE.test(text) || NOT_VEHICLE.test(text)) return { text, changed: false };
    const out = text.replace(/ジーディーピー|ジ[ーｰ]?ディ[ーｰ]?ピ[ーｰ]?/g, 'GTP').replace(/(?<![A-Za-z0-9])g[dt]p(?![A-Za-z0-9])/gi, 'GTP');
    return { text: out, changed: out !== text };
  }
  return { create, parse, fmtLap, normalizeClassWords };
});
