(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PitwallSymptomMemory = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // 315：給油後にDriverが訴えた症状を、次のレースの給油後に一度だけ思い出させる。
  // 保存するのは「申告」と取得できた観測を分けたもの。原因は仮説で、事実にしない。
  const MAX_RECORDS = 24;
  const MAX_AGE_MS = 90 * 24 * 60 * 60 * 1000;
  const AFTER_PIT_LAPS = 4;
  const TEMP_DIFF_C = 12;
  // 今の取得経路では保存していない値。観測したように扱わない。
  const NOT_CAPTURED = ['section_speed', 'steering', 'brake_throttle', 'tyre_temperature_live', 'aero_damage'];

  const norm = v => String(v == null ? '' : v).trim();
  const same = (a, b) => norm(a).toLowerCase() === norm(b).toLowerCase();
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);

  const KINDS = [
    ['understeer', /アンダー(?!カット)|曲がら(?:ない|なく)|フロント.{0,6}(?:食わ|入らない|逃げ)|under ?steer/i],
    ['oversteer', /オーバー(?!カット|テイク)(?:ステア|だ|が|気味|ばっか)|リア.{0,6}(?:流れ|滑|出る)|over ?steer/i],
    ['low_grip', /滑る|滑って|滑り|グリップ(?:が|し)?(?:ない|無い|なく)|no grip|sliding/i],
    ['off_track', /コースアウト|飛び出し|スピン|spun|went off|off track/i],
  ];
  const NEGATED = /(?:アンダー|オーバー|滑り|コースアウト|スピン).{0,8}(?:ない|なくな|なかった|してない|出てない|直っ|大丈夫|治っ)|no (?:under|over)steer/i;
  const NOT_A_REPORT = /なぜ|なんで|どうして|原因|何だった|もし|したら|どうなる|ならないように|気をつけ|why|what if/i;
  const AFTER_FUEL_WORDS = /(?:給油|ピット)(?:の|した|して)?(?:後|あと)|アウトラップ|after (?:the )?(?:stop|refuel|pit)/i;
  const OTHER_TIME = /前回|この前|昨日|last (?:time|race)/i;

  const QUESTION_SENTENCE = /[?？]\s*$|かな[。]?\s*$/;
  /** 問いかけの文を除いた、言い切りの部分。「…回した。タイヤが冷えたのかな」は前の文が申告。 */
  const statements = t => (t.match(/[^。！!？?]+[。！!？?]*/g) || []).filter(s => !QUESTION_SENTENCE.test(s)).join('');

  function offTrackClaim(text) {
    const t = norm(text).replace(/[０-９]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0));
    const m = t.match(/(?:コースアウト|飛び出し|スピン)[^\d]{0,6}(\d+)(?:\s*[、,〜~\-か]\s*(\d+))?\s*回/)
      || t.match(/(\d+)(?:\s*[、,〜~\-か]\s*(\d+))?\s*回[^。]{0,6}(?:コースアウト|飛び出し|スピン)/)
      || t.match(/(?:went off|spun)[^\d]{0,12}(\d+)(?:\s*(?:or|-|to)\s*(\d+))?\s*times/i);
    if (!m) return null;
    return { min: Number(m[1]), max: Number(m[2] || m[1]) };
  }

  function claimedCause(text) {
    const t = norm(text);
    if (/(?:タイヤ.{0,6}(?:冷|温ま)|低温|冷えて|cold ty)/i.test(t)) return 'cold_tyres';
    if (/損傷|壊れ|ダメージ|曲がっちゃ|damage/i.test(t)) return 'damage';
    if (/燃料.{0,6}重|重くなっ|heavy/i.test(t)) return 'fuel_weight';
    return null;
  }

  /** Driverの発言が、このレースの給油後の症状の申告かを読む。違えば null。 */
  function reportFromDriver(text, pit) {
    const t = norm(text);
    if (!t || NEGATED.test(t) || NOT_A_REPORT.test(t) || OTHER_TIME.test(t)) return null;
    const stated = statements(t);
    const kinds = KINDS.filter(([, re]) => re.test(stated)).map(([k]) => k);
    if (!kinds.length) return null;
    if (!pit || !(pit.completions >= 1)) return null;
    const since = num(pit.lap) !== null && num(pit.exitLap) !== null ? pit.lap - pit.exitLap : null;
    const said = AFTER_FUEL_WORDS.test(t);
    if (!said && !(since !== null && since >= 0 && since <= AFTER_PIT_LAPS)) return null;
    return { kinds, offTrack: offTrackClaim(stated), strong: /強|ひど|ばっか|すごい|かなり|badly|massive/i.test(t),
      cause: claimedCause(t), link: said ? 'driver_said_after_stop' : 'reported_within_laps_of_stop',
      text: t.slice(0, 180) };
  }

  function validIdentity(id) {
    return !!(id && norm(id.ownerRef) && id.custId !== null && id.custId !== undefined
      && norm(id.track) && norm(id.car) && norm(id.raceInstanceId));
  }

  function record(store, report, identity, context, nowMs) {
    const out = Array.isArray(store) ? store.map(r => ({ ...r })) : [];
    if (!report) return { store: out, record: null, reason: 'not_a_report' };
    if (!validIdentity(identity)) return { store: out, record: null, reason: 'identity_unavailable' };
    const id = 'symptom|' + identity.ownerRef + '|' + identity.raceInstanceId + '|' + context.completion;
    let rec = out.find(r => r.memory_id === id);
    if (rec && rec.deleted) return { store: out, record: null, reason: 'deleted_by_driver' };
    if (!rec) {
      rec = { version: 1, memory_id: id, ownerRef: identity.ownerRef, custId: identity.custId,
        track: identity.track, car: identity.car, seriesId: identity.seriesId ?? null,
        setupFingerprint: identity.setupFingerprint ?? null, trackTempC: num(identity.trackTempC),
        wetnessCode: num(identity.wetnessCode), raceInstanceId: identity.raceInstanceId,
        recordedAt: new Date(nowMs).toISOString(), deleted: false, retired: false,
        pit: { completion: context.completion, exitLap: num(context.exitLap), addedL: num(context.addedL) },
        claim: { kinds: [], offTrack: null, strong: false, link: report.link, texts: [] },
        cause: { claimed: null, status: 'unconfirmed' },
        observed: { preStopBestS: num(context.preStopBestS), postStopLapsS: [], offTrackLapsAfterStop: null, notCaptured: NOT_CAPTURED },
        results: [], corrections: [] };
      out.push(rec);
    }
    rec.claim.kinds = [...new Set(rec.claim.kinds.concat(report.kinds))];
    if (report.offTrack) rec.claim.offTrack = report.offTrack;
    rec.claim.strong = rec.claim.strong || report.strong;
    rec.claim.texts = rec.claim.texts.concat(report.text).slice(-5);
    if (report.cause) rec.cause.claimed = report.cause;
    while (out.length > MAX_RECORDS) out.shift();
    return { store: out, record: rec, reason: 'recorded' };
  }

  function observe(store, memoryId, observed) {
    return (Array.isArray(store) ? store : []).map(r => r.memory_id === memoryId
      ? { ...r, observed: { ...r.observed, ...observed } } : r);
  }

  /** 次のレースで使える記録。本人・コース・車両が一致し、条件が明らかに違うものは使わない。 */
  function recall(store, identity, nowMs) {
    if (!Array.isArray(store) || !validIdentity(identity)) return null;
    const usable = store.filter(r => {
      if (!r || r.version !== 1 || r.deleted || r.retired) return false;
      if (r.ownerRef !== identity.ownerRef || String(r.custId) !== String(identity.custId)) return false;
      if (!same(r.track, identity.track) || !same(r.car, identity.car)) return false;
      if (r.raceInstanceId === identity.raceInstanceId) return false;
      const age = nowMs - Date.parse(r.recordedAt);
      if (!(age >= 0 && age <= MAX_AGE_MS)) return false;
      if (r.seriesId !== null && identity.seriesId !== null && identity.seriesId !== undefined && r.seriesId !== identity.seriesId) return false;
      // 路面の濡れ具合（SDKのコード、1=dry）が片方だけ濡れている時は同じ条件と扱わない。
      const wet = v => (num(v) === null || v <= 0 ? null : v > 1);
      if (wet(r.wetnessCode) !== null && wet(identity.wetnessCode) !== null && wet(r.wetnessCode) !== wet(identity.wetnessCode)) return false;
      return true;
    }).sort((a, b) => Date.parse(a.recordedAt) - Date.parse(b.recordedAt));
    const rec = usable.pop();
    if (!rec) return null;
    const differences = [];
    if (num(rec.trackTempC) !== null && num(identity.trackTempC) !== null && Math.abs(rec.trackTempC - identity.trackTempC) >= TEMP_DIFF_C) differences.push('track_temp');
    if (rec.setupFingerprint && identity.setupFingerprint && rec.setupFingerprint !== identity.setupFingerprint) differences.push('setup');
    return { record: rec, differences };
  }

  const WORDS = {
    jp: { understeer: 'アンダー', oversteer: 'オーバー', low_grip: '滑り', off_track: 'コースアウト',
      cold_tyres: 'タイヤの温度', damage: '損傷', fuel_weight: '燃料の重さ', track_temp: '路温', setup: 'セット' },
    en: { understeer: 'understeer', oversteer: 'oversteer', low_grip: 'low grip', off_track: 'going off',
      cold_tyres: 'tyre temperature', damage: 'damage', fuel_weight: 'fuel weight', track_temp: 'track temperature', setup: 'setup' },
  };

  function cautionLine(found, lang) {
    if (!found || !found.record) return '';
    const jp = lang === 'jp', w = WORDS[jp ? 'jp' : 'en'], r = found.record;
    const handling = r.claim.kinds.filter(k => k !== 'off_track').map(k => w[k]);
    const off = r.claim.offTrack;
    const times = off ? (off.min === off.max ? String(off.min) : off.min + (jp ? '〜' : ' to ') + off.max) : null;
    const wentOff = r.claim.kinds.includes('off_track');
    const cause = r.cause.claimed;
    if (jp) {
      let text = '前回ここでは、給油後に' + (handling.length
        ? (r.claim.strong ? '強い' : '') + handling.join('と') + 'を訴えて' + (wentOff ? '、コースアウトが' + (times ? times + '回' : '') + 'あったと話していたわ。' : 'いたわ。')
        : 'コースアウトが' + (times ? times + '回' : '') + 'あったと話していたわ。');
      if (cause) text += '原因は' + w[cause] + 'かもという話で、確定はしていない。';
      if (found.differences.length) text += '今日は' + found.differences.map(d => w[d]).join('と') + 'が違う。';
      return text + 'アウトラップは曲がり方を確かめてね。';
    }
    let text = 'Last time here after the stop you reported ' + (handling.length ? (r.claim.strong ? 'strong ' : '') + handling.join(' and ') : '')
      + (wentOff ? (handling.length ? ', and ' : '') + 'going off' + (times ? ' ' + times + ' times' : '') : '') + '.';
    if (cause) text += ' You suggested ' + w[cause] + '; that is not confirmed.';
    if (found.differences.length) text += ' ' + found.differences.map(d => w[d]).join(' and ') + ' differ today.';
    return text + ' Check how it turns on the out lap.';
  }

  /** 思い出させた直後・申告した直後の、訂正・削除・結果の発言。対象が無ければ null。 */
  function amendment(text) {
    const t = norm(text);
    if (/(?:その|あの|前回の|今の|症状の)(?:記録|記憶).{0,6}(?:消して|削除|忘れて)|(?:delete|forget|remove) (?:that|the) (?:record|memory|note)/i.test(t)) return { type: 'delete' };
    const count = t.match(/回数.{0,6}(?:違|ちが)[^\d]*(\d+)?|(?:コースアウト|スピン)は?(\d+)回(?:だった|だけ|じゃなく|ではなく)|only (?:went off|spun) (\d+)/i);
    if (count) { const n = count[1] || count[2] || count[3]; return { type: 'count', count: n === undefined ? null : Number(n) }; }
    const cause = t.match(/(?:原因は|あれは|それは).{0,16}?(?:じゃなく(?:て)?|ではなく(?:て)?)(.+)$/);
    if (cause) { const c = claimedCause(cause[1]); if (c) return { type: 'cause', cause: c }; }
    const direct = t.match(/(?:原因は|あれは|それは)(.{0,20}(?:だった|だと思う|のせい))/);
    if (direct && claimedCause(direct[1])) return { type: 'cause', cause: claimedCause(direct[1]) };
    if (/(?:今回|今日).{0,10}(?:大丈夫|出てない|出なかった|問題ない)|(?:all good|no issue) (?:this time|today)/i.test(t)) return { type: 'not_reproduced' };
    return null;
  }

  function amend(store, memoryId, change, raceInstanceId, nowMs) {
    const out = Array.isArray(store) ? store.map(r => ({ ...r })) : [];
    const r = out.find(x => x.memory_id === memoryId && !x.deleted);
    if (!r || !change) return { store: out, record: null, reason: 'record_unavailable' };
    const note = { ...change, at: new Date(nowMs).toISOString() };
    if (change.type === 'delete') {
      // 削除は本文も残さない。
      Object.assign(r, { deleted: true, claim: null, observed: null, cause: null, results: [], corrections: [] });
      return { store: out, record: r, reason: 'deleted' };
    }
    r.corrections = (r.corrections || []).concat(note).slice(-8);
    if (change.type === 'count') r.claim = { ...r.claim, offTrack: change.count === null ? null : { min: change.count, max: change.count } };
    if (change.type === 'count' && change.count === 0) r.claim.kinds = r.claim.kinds.filter(k => k !== 'off_track');
    if (change.type === 'cause') r.cause = { claimed: change.cause, status: 'driver_corrected_unconfirmed' };
    if (change.type === 'not_reproduced') {
      r.results = (r.results || []).filter(x => x.raceInstanceId !== raceInstanceId)
        .concat({ raceInstanceId, outcome: 'not_reproduced', at: note.at }).slice(-6);
      if (r.results.filter(x => x.outcome === 'not_reproduced').length >= 2) r.retired = true;
    }
    if (!r.claim.kinds.length) r.retired = true;
    return { store: out, record: r, reason: change.type };
  }

  return { reportFromDriver, record, observe, recall, cautionLine, amendment, amend, offTrackClaim, claimedCause, NOT_CAPTURED };
}));
