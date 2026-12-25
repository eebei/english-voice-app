"""
OMORAY PITWALL - iRacing Bridge  BUILD 2026-07-04-039
Reads iRacing shared memory directly
Features: lap times, personal best, tire temps, iRating, SOF, Safety Rating, track info
Requires: pip install websockets
Usage: python bridge.py
"""

import asyncio
import copy
import os
import sys
import json
import re
import mmap
import ctypes
import struct
import time
import math
import random
import uuid
import dataclasses
import hashlib
import canonical_lifecycle_snapshot as canonical_mod
import durable_recovery as recovery_mod
from datetime import datetime
import threading
import websockets

# ⚠️標準出力/エラーをutf-8に。Windowsコンソールはcp932で、Lunaの返答に含まれる — や · 等を
#   printするとUnicodeEncodeErrorで落ちていた（2026/7/7の接続断の主因）。またmain.js(Electron)は
#   bridgeのstdoutをそのままデバッグログに書くため、cp932化けが「?」としてログに残る問題もあった。
#   utf-8に固定すれば print が落ちず、ログにも正しい日本語が残る（errors=replaceで最後の保険）。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ★2026-07-21（Codexレビュー P0-2）：ヘッダーオフセット定数・共有メモリreaderは irsdk_mem.py が
#   唯一の真実源。log_strategy_timeseries.py が独自定義とズレて共有メモリを誤読した事故と、
#   独自FFI実装がargtypesを欠いていた事故の再発防止。
import irsdk_mem
import race_lifecycle
import class_map
import driver_activity as driver_activity_mod
import final_lap
import fuel_strategy as fuel_strategy_mod
import strategy_options as strategy_options_mod
import plan_fuel_authority as plan_fuel_authority_mod
import session_race_state as session_race_state_mod
import session_authority as session_authority_mod
import gap_authority
import relative_gap as relative_gap_mod
import pit_loss_calibrator as pit_loss_calibrator_mod
import field_snapshot as field_snapshot_mod
import pit_exit_forecaster as pit_exit_forecaster_mod
import pit_cycle_tracker as pit_cycle_tracker_mod
import endurance_handoff as endurance_handoff_mod
import endurance_fuel as endurance_fuel_mod
import practice_profile
import gap_call_policy as gap_call_policy_mod
import driving_style as driving_style_mod
import authoritative_race_facts as race_facts_mod
import driver_pit_event as driver_pit_event_mod
import plan_lifecycle as plan_lifecycle_mod
import bridge_plan_lifecycle_adapter as plan_lifecycle_adapter
import debrief_outcomes as debrief_outcomes_mod
import driver_plan_command as driver_plan_command_mod
import fixed_target_authority as fixed_target_authority_mod
import fuel_reference_planning as fuel_reference_mod
import box_authority_delivery as box_authority_delivery_mod
import observability_trace as observability_trace_mod

# ⚠️ビルドを更新したらここを必ず変える（ログでexe版を判別するため。今まで固定で混乱の元だった）。
BUILD_VERSION = "Build 322.5 (conversation, debrief and race radio updates)"
PORT = 8765
connected_clients = set()
loop = None

# ログは実行ファイル（exe/py）と同じ場所に書く（どこに置いても動く）
try:
    _base = os.path.dirname(os.path.abspath(sys.argv[0])) or os.getcwd()
except Exception:
    _base = "."
LOG_PATH = os.path.join(_base, "bridge_log.txt")

# ⚠️PTT/音量設定は実行ファイルと同じ場所ではなく、OS標準の永続フォルダに保存する。
# desktop版はportable形式で毎回ランダムな一時フォルダに展開されるため、_base基準だと
# 設定ファイルも使い捨てフォルダに書かれ、次回起動時には消えている（設定が復元されない不具合の原因）。
try:
    _appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    _config_dir = os.path.join(_appdata, "OMORAY-PITWALL")
    os.makedirs(_config_dir, exist_ok=True)
except Exception:
    _config_dir = _base
PTT_CONFIG_PATH = os.path.join(_config_dir, "ptt_config.json")
VOL_CONFIG_PATH = os.path.join(_config_dir, "vol_config.json")
MIC_CONFIG_PATH = os.path.join(_config_dir, "mic_config.json")
PIT_LOSS_PATH = os.path.join(_config_dir, "pit_loss_calibration.json")
RECOVERY_PATH = os.path.join(_config_dir, "strategy_recovery_v1.json")

# ── PTT（プッシュ・トゥ・トーク）状態 ──
ptt_binding = None        # {"joy": int, "button": int, "name": str}
ptt_capturing = False     # 設定モード（次に押されたボタンを登録）
ptt_pressed = False       # 現在押下中か
ptt_lang = "ja-JP"        # STT言語（選択キャラに追従。English勢=en-GB/en-US、日本語勢=ja-JP）
ptt_mismatch_warned = False  # 登録デバイスが見つからない事を通知済みか（毎スキャンで連呼しない）
ptt_discard_recording = False  # rendererがbusy等で拒否した即時録音をSTTへ送らない

# ── コスト計測用session_id（rendererから受け取りメモリ保持。認証には使わない）──
usage_session_id = None
chief_engineer_config = {'enabled': False, 'roster': [], 'current_index': 0}

# ── 音量ボタン（ステアリングのダイヤル/ボタンで走行中に音量上下）──
vol_binding = {"up": None, "down": None}   # 各 {"joy": int, "button": int}
vol_capturing = None       # 設定モード中の対象 'up' | 'down' | None
vol_pressed = {"up": False, "down": False} # 各方向の現在押下状態（エッジ検出用）

def load_ptt_config():
    global ptt_binding
    try:
        with open(PTT_CONFIG_PATH, "r", encoding="utf-8") as f:
            ptt_binding = json.load(f)
    except Exception:
        ptt_binding = None

def save_ptt_config():
    try:
        with open(PTT_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(ptt_binding, f)
    except Exception:
        pass

def load_vol_config():
    global vol_binding
    try:
        with open(VOL_CONFIG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
            if isinstance(d, dict):
                vol_binding = {"up": d.get("up"), "down": d.get("down")}
    except Exception:
        vol_binding = {"up": None, "down": None}

def save_vol_config():
    try:
        with open(VOL_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(vol_binding, f)
    except Exception:
        pass

TTS_API_KEY = ""  # bridgeはRailway STT proxyを使うので空でもOK（直接Google API呼ばない場合）

# 独自ドメインのDNS障害からBridgeのSTT経路を分離する。
RAILWAY_URL = "https://english-voice-app-production.up.railway.app"

# コーナー単位サイドバイサイド検知の舵角しきい値（ラジアン）。
# ⚠️車種でステアリング比が違う(GT3は切れ角大、フォーミュラは小さい)ため固定値の限界あり。
# 実走テストで誤検知/未検知が出たら、この2値をチューニングする(Yuji方針・2026-07-14)。
CORNER_ENTRY_RAD = 0.10   # 約5.7度。これを超えたら「コーナー進入」候補
CORNER_EXIT_RAD = 0.04    # 約2.3度。これを下回ったら「コーナー脱出」候補（ヒステリシスで閾値付近のふらつき対策）
STOPPED_WARN_SEC = 10.0   # 前方停止車両は10秒圏内で警告（高速接近時の回避時間を確保）
STOPPED_REARM_SEC = 12.0  # 10秒境界付近の揺れによる連呼を防ぐ再武装ヒステリシス

# ── 発話タイミング「間合い」ゲート（Version A・2026-07-16 Yuji設計。舵角も加味）──
# よく喋るAIでなく"間合いを読むエンジニア"。プロアクティブ無線(ラップタイム/ペース/ギャップ等)は
# ブレーキング/コーナリング中に"喋り始めない"。ほぼ直進かつブレーキ踏んでない窓でだけ開始する。
# 安全直結(隣接車/クラッシュ/損傷等)は常に即・ゲート無視。既に喋ってるのは止めない(開始だけゲート)。
# ⚠️車種でステア比が違うので実走で要チューニング。閾値は初期値。
SPEAK_STEER_RAD = 0.12    # 約7度未満＝ほぼ直進とみなす
SPEAK_BRAKE_TH  = 0.12    # ブレーキ12%未満＝ブレーキしてないとみなす
SPEAK_HOLD_MAX  = 4.0     # 窓が開くまでの最大保留秒。これを超えた古い情報は捨てる（陳腐化防止）

# シリーズ固有のクラス略称/飾り名を、口頭で分かりやすい一般的なカテゴリー名に変換する
# （例：IMSA23シリーズのGT3規定クラスは"IMSA23"という略称だが、喋る時は"GT3"の方が伝わる）。
# ⚠️iRacingはシリーズ/AIレースごとにクラス名へ独自の飾り名を付ける（例「Crev GT3 2026」）。
#   ①まず完全一致の別名表、②無ければ名前に標準カテゴリー語(GT3/GTP等)が含まれていればそこへ丸める。
#   これで新シリーズが「〇〇 GT3 20XX」等でも自動で「GT3」に集約される(Yuji方針・2026-07-14/16)。
CLASS_NAME_ALIASES = {'IMSA23': 'GT3', 'Dallara P217': 'P217', 'Dallara P217 LMP2': 'P217'}
# 順序＝より具体的/長いトークンを先に（"GT3"が"GTP"等に誤マッチしないよう単語単位で判定）。
_CLASS_CATEGORY_TOKENS = ['GTP', 'LMP2', 'LMP3', 'GT3', 'GT4', 'GTE', 'P217', 'TCR']

def _norm_class_name(name):
    if not name:
        return name
    if name in CLASS_NAME_ALIASES:
        return CLASS_NAME_ALIASES[name]
    _u = name.upper()
    for _tok in _CLASS_CATEGORY_TOKENS:
        if _tok in _u:
            return _tok
    return name

_ORDINALS_EN = {1: '1st', 2: '2nd', 3: '3rd', 4: '4th', 5: '5th'}

def _class_id_txt_en(class_name, class_pos):
    label = _norm_class_name(class_name) or 'faster class'
    if class_pos and 1 <= class_pos <= 5:
        return label + ' ' + _ORDINALS_EN[class_pos] + ' car'
    return label + ' class'

def _fmt_gap(g):
    # 車間秒数の読み上げ用フォーマット。ぴったりの数字(9.0/10.0)は小数点を出さない
    # （「9秒」でなく「9.0秒」とTTSが律儀に読んでしまう問題への対応・Yuji指摘2026-07-14）。
    r = round(g, 1)
    return str(int(r)) if r == int(r) else str(r)

def _catchup_stage_of(g):
    # 段階的キャッチアップ/ディフェンスコールの距離帯判定（10/7/3秒。316：1.5秒段階は撤去）
    if g <= 3.0: return 3
    if g <= 7.0: return 2
    if g <= 10.0: return 1
    return 0

def log(msg):
    line = "[" + datetime.now().strftime("%H:%M:%S") + "] " + msg
    # ⚠️Windowsコンソールはcp932。会話ログ(Lunaの返答)に含まれる — や · 等cp932に無い文字を
    #   printするとUnicodeEncodeErrorが発生し、呼び出し元のWS接続ハンドラごとクラッシュ→
    #   ブラウザ切断→「Connection error」の主因だった(2026/7/7判明)。printを絶対に例外で
    #   落とさないよう保護する。ファイル(utf-8)には完全な文字列を残す。
    try:
        print(line, flush=True)
    except Exception:
        try:
            print(line.encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:
            pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

# WO020: bounded allowlisted trace of canonical lifecycle transitions and staged event/ACK
# dispatch results. Observation only (nothing reads it back); lines go through log().
BRIDGE_TRACE = observability_trace_mod.BridgeTrace(emit=lambda line: log(line))

# ── マイク入力（PTT用・ネイティブキャプチャ）──
# pyaudioでマイクから直接音声をキャプチャ（フルスクリーン背後でも動作）
ptt_audio = None
ptt_recording = False
ptt_test_active = False       # マイクテストモード（レベルメーターだけ流す・STT送信しない）
selected_mic_index = None     # 使用する入力デバイスのindex。None=システム既定

def load_mic_config():
    global selected_mic_index
    try:
        with open(MIC_CONFIG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
            idx = d.get("index")
            selected_mic_index = idx if isinstance(idx, int) else None
    except Exception:
        selected_mic_index = None

def save_mic_config():
    try:
        with open(MIC_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"index": selected_mic_index}, f)
    except Exception:
        pass

def init_mic():
    global ptt_audio
    try:
        import pyaudio
        ptt_audio = pyaudio.PyAudio()
        log("PTT: pyaudio initialized")
        return True
    except Exception as e:
        log("PTT: pyaudio init failed - " + str(e))
        return False

def _fix_device_name(raw, idx):
    """Windowsのマイクデバイス名がPyAudio経由で文字化けする（日本語Windowsでcp932の名前が誤デコード
    される）ため、安全な範囲で復元する。①正しい名前(ASCII/正しく復号済み)は壊さない ②cp932バイトが
    latin-1で誤デコードされた典型的な化けはround-tripで日本語に戻す ③空/不明なら番号ラベル。
    ※PyAudioの復号経路は環境依存で、UTF-8のロス付きデコードで元が失われている場合は復元不可＝ベスト
      エフォート。どちらにせよ選択はindexで行い、★(既定)とテスト/メーターで確実に選べるようにしてある。"""
    try:
        s = raw if isinstance(raw, str) else bytes(raw).decode('cp932', 'replace')
    except Exception:
        s = None
    if not s:
        return 'Microphone ' + str(idx)
    if all(ord(c) < 128 for c in s):   # ASCIIのみ＝化けようがない
        return s
    try:
        recovered = s.encode('latin-1').decode('cp932')   # latin-1で誤デコードされたcp932を戻す
        if recovered and '�' not in recovered:
            return recovered
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass   # 正しい日本語(latin-1に載らない)や復元不可はそのまま返す
    return s

def _clean_display_name(raw, idx):
    """表示用のデバイス名を整える。Windowsのマイク名は「<日本語の説明> (<英語のデバイス名>)」形式が多く、
    括弧内の英語が確実な識別子。前置きの日本語(化ける/冗長)は捨てて括弧内の英語を優先する
    (Yuji方針：英語で足りるなら日本語省略＝文字化けも消える)。括弧が無ければ復元済みの名前をそのまま。"""
    fixed = _fix_device_name(raw, idx)
    m = re.search(r'\(([^()]*[A-Za-z][^()]*)\)', fixed)   # 英字を含む括弧内＝英語デバイス名
    if m:
        inner = m.group(1).strip()
        if inner:
            return inner
    return fixed

def list_input_devices():
    """マイク(入力デバイス)を列挙。[{index,name,is_default}] を返す（UIのマイク選択用）。
    同一デバイスがWindowsの複数のオーディオ方式(MME/DirectSound/WASAPI等)で重複して出るので、
    表示名で重複を1つに絞る(Yuji方針B：利用者が迷わないように)。既定デバイスは優先して残す。"""
    devices = []
    if not ptt_audio:
        return devices
    try:
        default_idx = None
        try:
            default_idx = ptt_audio.get_default_input_device_info().get('index')
        except Exception:
            default_idx = None
        seen = {}   # 表示名 -> devicesの要素（重複排除・既定優先）
        for i in range(ptt_audio.get_device_count()):
            try:
                info = ptt_audio.get_device_info_by_index(i)
                if int(info.get('maxInputChannels', 0)) <= 0:
                    continue
                disp = _clean_display_name(info.get('name'), i)
                is_def = (i == default_idx)
                if disp in seen:
                    # 既に同名あり＝重複。既定デバイスなら、そちらのindexに差し替えて★を付ける。
                    if is_def and not seen[disp]['is_default']:
                        seen[disp]['index'] = i
                        seen[disp]['is_default'] = True
                    continue
                entry = {'index': i, 'name': disp, 'is_default': is_def}
                seen[disp] = entry
                devices.append(entry)
            except Exception:
                continue
    except Exception as e:
        log("mic enumerate error: " + str(e))
    return devices

def _rms_level(data):
    """16bit PCMチャンクの音量を0-100で返す（レベルメーター用）。約5000で満タン相当。"""
    try:
        import array, math
        a = array.array('h')
        a.frombytes(data)
        n = len(a)
        if not n:
            return 0
        s = 0
        for v in a:
            s += v * v
        rms = math.sqrt(s / n)
        return max(0, min(100, int(rms / 5000 * 100)))
    except Exception:
        return 0

# ★WO016：PTTテイクの識別子。物理down edgeで録音開始と同時に採番し、down/up broadcastと
#   そのテイクの全終端（ptt_audio/ptt_diagnostic/ptt_error/mic_error）へ同じ値を載せる。
#   Desktopは到着順（FIFO）ではなくこの値でテイクを同定する。process epochを含むため、
#   Bridge再起動を跨いだ旧テイクは別物として識別できる。
ptt_capture_seq = 0
ptt_current_capture_id = None

def _ptt_capture_fields(capture_id):
    return {'capture_id': capture_id, 'bridge_process_epoch': canonical_mod.PROCESS_EPOCH}

def start_ptt_record():
    global ptt_recording, ptt_discard_recording, ptt_capture_seq, ptt_current_capture_id
    if not ptt_audio:
        return False
    if ptt_recording:
        log("PTT: duplicate start ignored")
        return False
    ptt_capture_seq += 1
    ptt_current_capture_id = '%s:ptt:%d' % (canonical_mod.PROCESS_EPOCH, ptt_capture_seq)
    ptt_discard_recording = False
    ptt_recording = True
    log("PTT: recording started (native pyaudio) capture_id=%s" % ptt_current_capture_id)
    return True

def _ptt_physical_edge(pressed):
    """物理PTTの立ち上がり/立ち下がりエッジ。録音の開始/停止を先に行い、その後で
    同じテイクのcapture_id/epoch付きでdown/upをbroadcastする（★WO016）。"""
    if pressed:
        start_ptt_record()
        event = dict({'type': 'ptt', 'state': 'down'}, **_ptt_capture_fields(ptt_current_capture_id))
    else:
        stop_ptt_record()
        event = dict({'type': 'ptt', 'state': 'up'}, **_ptt_capture_fields(ptt_current_capture_id))
    broadcast(event)
    return event

def _ptt_renderer_start(capture_id):
    """Rendererのptt_start CMD。capture_idがあれば、それは物理edgeで既に開始済みのテイクの
    確認にすぎない——一致すれば何もしない、不一致（遅延した旧テイクの確認）は無視する。
    どちらの場合も新しいテイクを開始しない。capture_id無し（旧Renderer）は従来どおり開始する。"""
    if capture_id is None:
        return start_ptt_record()
    if capture_id == ptt_current_capture_id and ptt_recording:
        return False
    log("PTT: renderer ptt_start for non-current take ignored capture_id=%s current=%s recording=%s"
        % (capture_id, ptt_current_capture_id, ptt_recording))
    return False

def _ptt_renderer_stop(capture_id):
    """Rendererのptt_stop CMD。capture_idがあれば、そのテイクが今も録音中の時だけ止める。"""
    if capture_id is None:
        return stop_ptt_record()
    if capture_id == ptt_current_capture_id and ptt_recording:
        return stop_ptt_record()
    log("PTT: renderer ptt_stop for non-current take ignored capture_id=%s current=%s"
        % (capture_id, ptt_current_capture_id))
    return False

def stop_ptt_record():
    global ptt_recording
    if not ptt_recording:
        log("PTT: duplicate stop ignored")
        return False
    ptt_recording = False
    log("PTT: recording stopped, sending to STT...")
    return True

def abort_ptt_record():
    """即時録音開始後、rendererがbusyなら現在テイクを破棄する。"""
    global ptt_recording, ptt_discard_recording
    ptt_discard_recording = True
    ptt_recording = False
    log("PTT: recording aborted by renderer")

def record_ptt_audio():
    """バックグラウンドスレッド：キャプチャ要求(録音 or マイクテスト)ごとにストリームを開き、
    入力レベルをUIへ流す。録音時はWAV化してSTTへ送る。テスト時はレベルのみ。
    ⚠️ストリームをキャプチャの都度開き直すことで、UIでマイクを切り替えたら次のキャプチャから
      即反映される（旧実装は起動時に"システム既定"デバイスで1回だけ開いて固定していた——SIM PCで
      別デバイスが既定になっていると無音を拾い「didn't catch that」になる根本原因だった）。"""
    global ptt_recording, ptt_test_active, ptt_discard_recording
    if not ptt_audio:
        log("PTT record: pyaudio not initialized, skipping")
        return
    import pyaudio
    CHUNK = 1024
    FORMAT = pyaudio.paInt16   # LINEAR16 = Google STT互換（Float32ではない）
    while True:
        if not (ptt_recording or ptt_test_active):
            time.sleep(0.03)
            continue
        if _ptt_record_one_stream(FORMAT, CHUNK) == 'open_failed':
            time.sleep(0.3)


def _ptt_record_one_stream(fmt, chunk):
    """★WO016：1回のstream open〜closeを、open前に固定したテイクへ帰属させる。
    open待ちの間にup→次のdownが起きても、失敗・frame・終端を新しいテイクへ付け替えない。"""
    global ptt_recording, ptt_test_active
    dev_idx = selected_mic_index   # このキャプチャで使うデバイス（切替を都度反映）
    take_at_open = ptt_current_capture_id if ptt_recording else None
    try:
        stream = ptt_audio.open(format=fmt, channels=PTT_CHANNELS, rate=PTT_RATE,
                                input=True, frames_per_buffer=chunk,
                                input_device_index=dev_idx)
    except Exception as e:
        log("PTT: mic open failed (device=%s): %s" % (str(dev_idx), str(e)))
        # 失敗はopen前に固定したテイクの終端。open中に始まった別テイクへは付けない。
        err = {'type': 'mic_error', 'message': str(e)}
        if take_at_open and take_at_open not in _ptt_terminated_captures:
            _ptt_terminated_captures.add(take_at_open)
            err.update(_ptt_capture_fields(take_at_open))
        broadcast(err)
        # 録音を止めるのは、失敗したテイク自身がまだ現行の時だけ（新しいテイクは次のopenで続行）。
        if not (ptt_recording and ptt_current_capture_id != take_at_open):
            ptt_recording = False
        ptt_test_active = False
        return 'open_failed'
    log("PTT: mic stream open (device=%s)" % str(dev_idx))
    frames = []
    cap_id = take_at_open   # open前に録音中なら、そのテイク。マイクテスト中なら最初の録音frameで確定
    _tick = 0
    try:
        while ptt_recording or ptt_test_active:
            if cap_id is not None and ptt_current_capture_id != cap_id:
                # 固定したテイクは終わり、次のテイクが始まった。2テイクを1つに混ぜない。
                break
            try:
                data = stream.read(chunk, exception_on_overflow=False)
            except Exception as e:
                log("PTT read error: " + str(e))
                break
            if ptt_recording:
                if cap_id is None:
                    cap_id = ptt_current_capture_id
                elif ptt_current_capture_id != cap_id:
                    break
                frames.append(data)
            _tick += 1
            if _tick % 2 == 0:   # 約8回/秒でレベル送信（メーター用・軽量）
                broadcast({'type': 'mic_level', 'level': _rms_level(data)})
    finally:
        try:
            stream.stop_stream(); stream.close()
        except Exception:
            pass
    broadcast({'type': 'mic_level', 'level': 0})   # メーターを戻す
    if cap_id is None and ptt_current_capture_id and not ptt_recording \
            and ptt_current_capture_id not in _ptt_terminated_captures:
        # 録音が1frameも取れないまま止まったテイクも、無言にせず終端を返す。
        cap_id = ptt_current_capture_id
    if cap_id is None:
        return 'test_only'   # マイクテストのみ（テイクなし）
    _finish_ptt_capture(cap_id, frames, dev_idx, ptt_audio.get_sample_size(fmt))
    return 'finished'


PTT_RATE = 16000
PTT_CHANNELS = 1
_ptt_terminated_captures = set()   # 終端broadcast済みのcapture_id（1テイク1終端）


def _finish_ptt_capture(capture_id, frames, dev_idx, sample_width, wav_dir=None):
    """★WO016：1テイクにつき終端を必ず1件だけ、元のcapture_id付きでbroadcastする。
    ptt_audio / ptt_diagnostic(aborted/no_frames/too_short/no_signal) / ptt_error(wav_error)。
    戻り値は送った終端event（試験用）。"""
    global ptt_discard_recording
    import base64, wave
    if capture_id in _ptt_terminated_captures:
        log("PTT: duplicate terminal suppressed capture_id=%s" % capture_id)
        return None
    _ptt_terminated_captures.add(capture_id)
    if len(_ptt_terminated_captures) > 200:
        _ptt_terminated_captures.clear()
        _ptt_terminated_captures.add(capture_id)
    fields = _ptt_capture_fields(capture_id)

    def emit(event):
        event.update(fields)
        broadcast(event)
        return event
    if ptt_discard_recording:
        ptt_discard_recording = False
        log("PTT: discarded aborted recording capture_id=%s" % capture_id)
        return emit({'type': 'ptt_diagnostic', 'reason': 'aborted'})
    if not frames:
        log("PTT DIAG: no_frames capture_id=%s device=%s" % (capture_id, str(dev_idx)))
        return emit({'type': 'ptt_diagnostic', 'reason': 'no_frames', 'duration': 0})
    # WAVファイルはWindows対応パスに（/tmpはWindows未対応）
    wav_file = os.path.join(wav_dir or _base, "ptt_audio.wav")
    raw = b''.join(frames)
    # ── マイク自動ゲイン（2026-07-17 Yuji方針）──
    # 静かなマイクでもSTTが通るよう、ピーク音量を目標まで自動で底上げする。3人中2人が
    # マイク音量問題を踏んだため、Windowsをいじらせずアプリ側で吸収する。無音は増幅しない
    # （ノイズを大きくしないため）。クリップは飽和処理。audioop不可の環境では黙ってスキップ。
    peak = 0
    try:
        import audioop
        peak = audioop.max(raw, 2)          # 2バイト=16bit
        TARGET = 22000                       # int16(32767)の約2/3。歪ませず十分な音量
        if 200 < peak < TARGET:              # 無音(<200)は触らない／既に十分なら触らない
            gain = min(8.0, TARGET / float(peak))
            raw = audioop.mul(raw, 2, gain)  # クリップは内部で飽和
            log("PTT: auto-gain x%.1f (peak %d -> ~%d)" % (gain, peak, int(peak * gain)))
    except Exception as _ge:
        log("PTT auto-gain skipped: " + str(_ge))
    try:
        # rawはLINEAR16のraw PCM(gain調整後)なので、byte数から正確な秒数を逆算できる
        # （WEBM_OPUS等の圧縮音声と違い、ここは推測不要の実測値）。
        duration_seconds = len(raw) / float(PTT_RATE * PTT_CHANNELS * sample_width)
        if duration_seconds < 0.35:
            log("PTT DIAG: too_short duration=%.2fs peak=%s device=%s" % (
                duration_seconds, str(peak), str(dev_idx)))
            return emit({'type': 'ptt_diagnostic', 'reason': 'too_short',
                         'duration': round(duration_seconds, 2)})
        if peak < 200:
            log("PTT DIAG: no_signal duration=%.2fs peak=%s device=%s" % (
                duration_seconds, str(peak), str(dev_idx)))
            return emit({'type': 'ptt_diagnostic', 'reason': 'no_signal',
                         'duration': round(duration_seconds, 2)})
        with wave.open(wav_file, 'wb') as wf:
            wf.setnchannels(PTT_CHANNELS)
            wf.setsampwidth(sample_width)
            wf.setframerate(PTT_RATE)
            wf.writeframes(raw)
        with open(wav_file, 'rb') as f:
            b64 = base64.b64encode(f.read()).decode()
        log("PTT: wav saved (%d bytes, %.2fs), sending to STT capture_id=%s" % (len(b64), duration_seconds, capture_id))
        # Python/urllibだけWindows DNS(getaddrinfo)に失敗し、同じPCのElectron側HTTPSは
        # 正常という実機事例が発生。STTもchat/TTSと同じElectron通信経路へ統一する。
        return emit({'type': 'ptt_audio', 'audio': b64,
                     'encoding': 'LINEAR16', 'sampleRateHertz': PTT_RATE,
                     'languageCode': ptt_lang,
                     'audioDurationSeconds': duration_seconds,
                     'usageSessionId': usage_session_id})
    except Exception as e:
        log("PTT wav/stt error: " + str(e))
        # 旧実装はここで無言だった。Desktopのテイクを待たせず明示的に閉じる。
        return emit({'type': 'ptt_error', 'reason': 'wav_error'})

# ══════════════════════════════════════════════════════════════════════════
# ★★2026-07-20 無線ディレクター（発話アーキテクチャの全面再設計）★★
# ══════════════════════════════════════════════════════════════════════════
# 【なぜ作ったか】
#   これまで発話の可否を各検知ロジックが「自分の中だけで」判断しており、全体を見る主体が
#   居なかった。その結果、正反対に見える2つの事故が同じ原因から起きた：
#     ・マルチクラス接近が12秒毎に94回連呼（自分しか見ていないので"うるさい"と気づけない）
#     ・停止車警告が構造的に永久沈黙（雑談用クールダウン last_battle_global が衝突警告を抑制
#       ＝低優先度が高優先度をダッキングしていた）
#     ・2026-07-20 実走では全判断コールが沈黙（検知24回・発話0回。ドライバー激怒）
#
# 【設計の由来】Yujiの言葉（SIMの振動スピーカー）：
#   「エンジン音は鳴り続けるが、シフトが来ればシフトが強調され、タイヤロックが来れば
#     エンジン音は隠れるぐらいになる。そういう仕組みになっているのか？」
#   ＝音響のサイドチェイン・ダッキング。無線コールも同じ構造にする。
#
# 【規則】
#   1. 優先度クラス P0(安全・即時) 〜 P5(雑談)
#   2. 上位が直近に喋っていたら下位は破棄する。**下位は上位を絶対に抑制できない**
#   3. P3〜P5 だけ発話予算で構造的に制限する（プロンプトでの「連呼するな」は守られなかった）
#   4. P0〜P2 は予算・ダッキングの対象外＝絶対に落とさない
#   5. ドライバーの「静かにして」は P3〜P5 の予算を絞るだけ。P0/P1 には効かせない
PRIORITY = {
    'qualifying_provisional_result': 2,
    # P0 安全・即時（0.1秒が命。絶対に落とさない）
    'stopped_ahead': 0, 'side_by_side': 0, 'crash_check': 0, 'damage_report': 0,
    # 315：インシデント点の通知は接触と限らない。読み上げ中でも左右の反射(P0)が割り込めるようP1（予算・ダッキングは対象外のまま）。
    'incident': 1,
    # 黄旗はコース閉塞の宣言そのもの。停止車両と同格で扱う（2026-08-30 修正2）。
    'yellow_flag': 0,
    # P1 安全・文脈（Yuji仕様：GT3は最も遅いクラス＝速い車の接近は危険。必ず報告する）
    'multiclass': 1, 'multi_car_straight': 1, 'pit_box_here': 1,   # pit_box_hereは期限が極端に短い
    # ↓Codex提案で格下げ：低SR/iRは物理的な即時危険ではない
    # A known dangerous driver ahead is not as immediate as a stopped car,
    # but it must never be ducked by a PB/lap-time call.
    'danger': 1,
    # P2 手順（タイミングが命）
    'pit_entry': 2, 'pit_exit': 2, 'pit_box_stop': 2, 'limiter_off': 2, 'pit_box_countdown': 2,
    # ★2026-07-24 Codex P0：post_contact_okはcrash_check(P0)発火の5秒後に必ず届かせたい"安否確認の第二声"。
    #   P4ではP0発話後の10秒duck windowで落とされる（DUCK_WINDOW={3:6,4:10,5:12}）→P2に置く
    #   （P2以上はduck対象外・かつ予算制限もない）。手順コールと同格＝タイミングを守る、で意味も揃う。
    'post_contact_ok': 2,
    # ★ベスト更新は祝う瞬間。予算で消されないようP2に置く（実走で沈黙しドライバーが落胆した）
    'personal_best': 2, 'session_best': 2,
    # Final Lapは時刻判断。P2でduck/budgetによる消費を防ぐ。
    'final_lap': 2, 'final_lap_notice': 2,
    # Checker fallback is a race-ending procedure, never default P5 chatter.
    'checker_out_notice': 2,
    # 燃料不足は数値根拠のP0。band dedupで連呼を防ぐ。
    'fuel_warning': 0, 'fuel_strategy_warning': 0, 'fuel_strategy_safe': 3,
    # 「プッシュ可」だった余裕が縮んだ訂正。運転判断なので通常情報より上。
    'fuel_margin_hold': 2,
    'initial_strategy_plans': 3,
    'strategy_plan_decision': 2,
    'strategy_plan_box_call': 1,
    # P3 戦略
    'first_lap': 3,
    'catchup': 3, 'defend': 3, 'battle': 3,
    # ★Build 266 Phase E：前提無効化による再計算の一文。戦略速報と同格。
    'strategy_recalculation': 3,
    # P4 情報
    'time_loss': 4, 'pace_check': 4, 'position_up': 4, 'position_down': 4,
    'rolling_gap': 4, 'gap_trend': 4, 'lap_time': 4,
}
DEFAULT_PRIORITY = 5                  # 未知は雑談扱い＝最も抑制される（安全側に倒れる）
DUCK_WINDOW = {3: 6.0, 4: 10.0, 5: 12.0}   # 上位が喋った直後、この秒数は下位を出さない
BUDGET_WINDOW = 60.0                  # 発話予算の観測窓（秒）
BUDGET_MAX = {3: 5, 4: 2, 5: 1}       # 窓内の最大発話回数（P3=戦略/P4=情報/P5=雑談）
#   ★2026-07-20 実走で順位コールが16秒に5連発したためP4を4→2へ、雑談も2→1へ絞った
QUIET_FACTOR = 0.4                    # ドライバーが「静かにして」と言った時に予算へ掛ける係数

_director = {'last_by_prio': {}, 'recent': [], 'quiet_until': 0.0}

# ★P0（2026-07-21 Codexレビュー再指摘）：director_gateはbroadcast()の唯一の関門なので、
#   race_lifecycle.director_active()もここに配線する。走行中ディレクター（レース無線）は
#   DEBRIEFで停止するが、終了案内（checker_out_notice等）は許可リストで個別に通す。
_lifecycle_state = race_lifecycle.RACING
DEBRIEF_ALLOWED_TRIGGERS = {'checker_out_notice'}

# ★2026-07-26 Unit E0 v3（Codex 再差戻し対応）：Driver Handoff/Inactive Driver 認識。
#   非搭乗中の本人向け自動発話を抑止するため broadcast() の入り口で判定する。
#   activity 計算本体は driver_activity.py の純粋関数で行い、ここでは結果保持のみ。
_driver_activity = driver_activity_mod.ACTIVE

# ★v3 Codex P0-1：手動「運転支援再開」シグナル。renderer からの WebSocket cmd
#   'resume_driving_support' で set され、poll_iracing() が 1フレーム分消費する。
#   PTT は非搭乗中の観戦者会話でも押されるため activity 判定源にできない
#   → 通常 PTT とは別経路の明示 CMD で本人再搭乗を確定。
_manual_resume_pending = False


def _set_driver_activity(state):
    """poll_iracing() から driver_activity 計算後に呼ぶ。module-level に保持し broadcast() から参照。"""
    global _driver_activity
    _driver_activity = state


def _mark_manual_resume_signal():
    """WebSocket cmd 'resume_driving_support' 受信時に呼ぶ。
    HANDOFF/INACTIVE 中の本人再搭乗確定シグナル。poll_iracing() が消費してクリア。"""
    global _manual_resume_pending
    _manual_resume_pending = True


def _consume_manual_resume_signal():
    """poll_iracing() が毎フレーム呼ぶ。フラグを読んでクリアし、値を返す。"""
    global _manual_resume_pending
    v = _manual_resume_pending
    _manual_resume_pending = False
    return v


# ★Build 266 Phase E：ドライバー申告（会話STT経由）の損傷報告キュー。
#   会話は renderer/server.js 側で処理されるため、STT確定テキストのうち
#   損傷関連と renderer が判断したものだけを WebSocket cmd 'driver_damage_report' で
#   bridge へ転送する。poll_iracing() が毎フレーム消費し、session_race_state へ記録する。
_pending_driver_damage_reports = []


def _queue_driver_damage_report(text):
    """WebSocket cmd 'driver_damage_report' 受信時に呼ぶ。"""
    global _pending_driver_damage_reports
    if isinstance(text, str) and text.strip():
        _pending_driver_damage_reports.append(text.strip())


def _consume_driver_damage_reports():
    """poll_iracing() が毎フレーム呼ぶ。キューを空にして返す。"""
    global _pending_driver_damage_reports
    v = _pending_driver_damage_reports
    _pending_driver_damage_reports = []
    return v


# ★Build 266 Codex差戻し#2：再計算は「記録」ではなく「実際の再計算」でなければならない。
#
#   トリガーが立つ場所（損傷検出・ドライバー申告・燃費/ペース乖離・クリーン3周）は、
#   フレームの前半にある。一方、再計算に必要な権威データ（残り周回・容量・ピット
#   リジョイン予測）はフレーム後半でしか揃わない。前半で再計算すると1周古い入力を
#   使うことになる。
#
#   そこで「トリガー検出」と「再計算の実行」を分離する。前半では pending に積むだけ、
#   後半で最新の権威データを入力して一度だけ実行する。同一フレームで複数トリガーが
#   立っても順に処理され、取りこぼさない。
# 前走車の乱流の外と言える最小ギャップ。これ未満は「クリーンエア」と呼ばない。
PLAN_C_CLEAN_AIR_GAP_S = 2.0


def _forecast_positions(forecast):
    """Pull (likely, worst) out of a pit-exit forecast, or None when the
    forecast cannot support a comparison.  Mirrors strategy_options'
    own reading so both sides judge rejoin on identical evidence."""
    if not isinstance(forecast, dict) or not forecast.get('available'):
        return None
    try:
        likely = int(forecast['likely']['position'])
        worst = int(forecast['worst']['position'])
    except (KeyError, TypeError, ValueError):
        return None
    if likely < 1 or worst < likely:
        return None
    return {'likely': likely, 'worst': worst}


def derive_plan_c_live_conditions(*, battle_context, car_on_pitroad_all,
                                  pit_now_forecast, pit_next_lap_forecast):
    """Read Plan C's 3 live-evidence conditions (rival pitted first / clean
    air / rejoin not worse) from the CURRENT frame's authority data.

    ★2026-09-16 Codex MD#4差戻し：以前はPlan Cの再検証をrecalculationが起きた
    frameの結果だけに頼り、decision-lock（周目境界で実際に確定・発話する箇所）は
    それをそのまま信じていた。poll loopの順序はdecision-lockが先・recalculation
    実行が後なので、frame Nの末尾で証明されたCを frame N+1 の decision-lock が
    「同一frameの証拠」のつもりで確定していたが、実際には1frame古い証拠だった。
    交通が塞がった・復帰予測が悪化した等、frame間でCの条件が崩れても検出できない。

    この関数はPlan Cの生条件導出そのものを一箇所へ集約し、①`_pending_recalculations`
    実行ブロック（既存の再計算）②decision-lock直前の再検証（新規）の両方が、
    重複実装ではなく**同じ関数**を呼ぶ。示せない条件はNoneのまま返す——「満たされている」
    と推測しない。
    """
    rival_pitted_first = None
    ahead_idx = (battle_context or {}).get('ahead_car_idx')
    if (isinstance(ahead_idx, int) and car_on_pitroad_all
            and ahead_idx < len(car_on_pitroad_all)):
        rival_pitted_first = bool(car_on_pitroad_all[ahead_idx])

    clean_air = None
    gap_ahead = (battle_context or {}).get('gap_ahead_s')
    if isinstance(gap_ahead, (int, float)):
        clean_air = bool(gap_ahead >= PLAN_C_CLEAN_AIR_GAP_S)

    rejoin_not_worse = None
    now_pos = _forecast_positions(pit_now_forecast)
    next_pos = _forecast_positions(pit_next_lap_forecast)
    if now_pos and next_pos:
        rejoin_not_worse = bool(next_pos['likely'] <= now_pos['likely']
                                and next_pos['worst'] <= now_pos['worst'])

    return {'rival_pitted_first': rival_pitted_first, 'clean_air': clean_air,
            'rejoin_not_worse': rejoin_not_worse}


def queue_recalculation(pending, *, reason, dedupe_key, driver_message=None,
                        broadcast_payload=None):
    """Add one pending recalculation.  Same (reason, dedupe_key) is never
    queued twice in one frame."""
    key = (reason, dedupe_key)
    if any((item.get('reason'), item.get('dedupe_key')) == key for item in pending):
        return pending
    return list(pending) + [{
        'reason': reason,
        'dedupe_key': dedupe_key,
        'driver_message': driver_message,
        'broadcast_payload': broadcast_payload,
    }]


def execute_recalculation(state, item, *, inputs, srs_mod, options_mod):
    """Run ONE queued recalculation against live authoritative inputs.

    Rebuilds Plan A/B/C from the measured numbers, re-selects, updates
    `active_plan`, and records the trace.  Returns `(new_state, verdict)`.

    `inputs` carries only values the bridge read from authoritative sources —
    nothing here infers or guesses.  When the inputs are not sufficient to
    rebuild plans, the previous plan is kept and the reason is recorded; the
    old assumption is never silently reused as if it had been re-checked.
    """
    reason = item.get('reason')
    # ★2026-09-16 Codex MD#5差戻し（P1）：次回再計算のpreviousも「最新の推薦」を使う
    #   （合意済みactiveではない）——Aの latched fuel-save target 等、推薦同士の連続性は
    #   合意の有無と無関係に保たれるべき契約のため。
    verdict = options_mod.reevaluate_plans(
        previous=state.get('recommended_plan_snapshot'),
        snapshot_id='recalc:%s:%s:%s' % (
            reason, inputs.get('session_num'), inputs.get('current_lap')),
        trigger_reason=reason,
        current_lap=inputs.get('current_lap') if isinstance(
            inputs.get('current_lap'), int) else -1,
        fuel_level_l=inputs.get('fuel_level_l'),
        recent_fuel_per_lap_l=inputs.get('recent_fuel_per_lap_l'),
        clean_laps_sampled=inputs.get('clean_laps_sampled'),
        crossings_to_finish=inputs.get('crossings_to_finish'),
        reserve_l=inputs.get('reserve_l', 0.5),
        effective_capacity_l=inputs.get('effective_capacity_l'),
        lap_dist_pct=inputs.get('lap_dist_pct'),
        amount_reserve_l=inputs.get('amount_reserve_l'),
        recent_pace_s=inputs.get('recent_pace_s'),
        baseline_pace_s=state.get('baseline_pace_s'),
        pit_now_forecast=inputs.get('pit_now_forecast'),
        pit_next_lap_forecast=inputs.get('pit_next_lap_forecast'),
        rival_pitted_first=inputs.get('rival_pitted_first'),
        clean_air=inputs.get('clean_air'),
        rejoin_not_worse=inputs.get('rejoin_not_worse'),
        fuel_save_recent_l_per_lap=inputs.get('fuel_save_recent_l_per_lap'),
        relative_pace_advantage_s=inputs.get('relative_pace_advantage_s'),
        position_forecasts=inputs.get('position_forecasts'),comparison_source=inputs.get('comparison_source'))
    if verdict.get('available') and isinstance(verdict.get('options'), dict):
        # ★2026-09-16 Codex MD#5差戻し（P1）：以前はここで`register_active_plan()`を
        #   無条件に呼んでいた。これはDriver合意より前——B推薦を作った直後、Desktop応答前
        #   でも`_session_race_state['active_plan']=='B'`になり得た。`plan_fuel_authority`
        #   等が`active_plan_snapshot`をフォールバックに読むため、未合意の推薦を
        #   「実行中の計画」として扱い得た。ここは`register_recommended_plan()`
        #   （合意を意味しない、推薦専用の状態）だけを更新する。合意済みactiveへの昇格は
        #   `build_strategy_decision()`のcommit（Plan A）と`resolve_strategy_proposal()`の
        #   accepted（Plan B/C）だけが行う。
        state = srs_mod.register_recommended_plan(
            state, plan_id=verdict.get('selected_plan'),
            plan_snapshot=verdict['options'],
            snapshot_id=(verdict['options'] or {}).get('snapshot_id'))
    state = srs_mod.recalculate_strategy(
        state, reason=reason,
        baseline_fuel_l_per_lap=(
            inputs.get('baseline_fuel_override')
            if inputs.get('baseline_fuel_override') is not None
            else state.get('baseline_fuel_l_per_lap')),
        recent_fuel_l_per_lap=inputs.get('recent_fuel_per_lap_l'),
        baseline_pace_s=(
            inputs.get('baseline_pace_override')
            if inputs.get('baseline_pace_override') is not None
            else state.get('baseline_pace_s')),
        recent_pace_s=inputs.get('recent_pace_s'),
        previous_plan=verdict.get('previous_plan'),
        selected_plan=verdict.get('selected_plan'),
        driver_message=item.get('driver_message'),
        session_time_s=inputs.get('session_time_s'),
        lap=inputs.get('current_lap'),
        dedupe_key=item.get('dedupe_key'))
    return state, verdict


def sync_desktop_strategy_options(*, verdict, strategy_options, active_decision_plan,
                                  strategy_options_decision_sent,
                                  strategy_options_box_call_sent,
                                  pending_strategy_proposal=None,
                                  strategy_options_proposal_sent=False):
    """Reflect a successful recalculation into the desktop-facing snapshot,
    and invalidate the decision/box-call lock when the recalculated plan
    differs from the plan that lock was opened for.

    ★2026-09-16 Codex MD#2差戻し（P1-1・P1-2）への対応:

    P1-1: 以前は `poll_iracing()` 内にこの代入をインライン（`if verdict...: strategy_options =
    verdict['options']`）で書き、テストは別実装の`apply_fix()`でそれを模倣していた。本番行を
    削除してもテストは合格し続けるため、証明になっていなかった。**この関数自体が本番の同期行**
    であり、`poll_iracing()`とテストの両方がこれを呼ぶ。どちらかが削除／改変されれば、
    もう一方の呼び出し元で振る舞いが変わり、テストが検出する。

    P1-2: `strategy_options`（最新の計算推薦）を更新するだけでは足りない。`strategy_options_decision_sent`
    と`strategy_options_box_call_sent`は、`active_decision_plan`（Driverへ提示・合意・採点対象になった
    決定）を基準に立てたフラグであり、再計算だけで進んだ`strategy_options.selected_plan`とは
    別の状態である。両者が食い違ったまま（＝decisionはPlan Aで開いたのに、strategy_optionsだけ
    Bへ進んだ）box call判定へ進むと、
      - 旧Aで`decision_sent=True`・box call未送信のままBへ再計算されると、Bが一度も
        「decision opened」を経ていないのに旧フラグでBの box call が発火し得る
        （未提示のPlanを提示済みとして扱う）
      - 旧Aで既に`box_call_sent=True`だと、Bへ再計算された後もその旧フラグがBの正当な
        box callを抑止し得る（提示すべきPlanを黙って握りつぶす）
    のどちらも起きる。再計算が実際にactive_decision_planの選択と異なるPlanへ動いた時だけ、
    両フラグをFalseへ戻し、decision-lock ブロックがそのPlanのために新しい`active_decision_id`
    を発行してから box call へ進むようにする（＝一度確定した決定を後から作り直さない、という
    既存の「捏造しない」契約は保つ——ここで戻すのは decision の中身ではなく、次に新しい決定を
    開く許可だけ）。Planが変わっていない再計算では何も戻さない（毎回の燃費更新で無駄な
    reannounceを起こさない）。

    ★2026-09-16 Codex MD#4差戻し（P1-2/P1-3）への対応で`pending_strategy_proposal`
    （Driver合意待ちの提案。合意されるまでactive_decision_planへ昇格しない）も同じ規律で
    無効化する。再計算が実際にPlanを動かした時、まだDriverが応答していない古い提案を
    残したまま新しい提案を出すと、どちらの応答か区別できなくなる——古い提案は無効化し、
    次のdecision-lockが新しい`decision_id`で提案し直す。

    ★2026-09-16 Codex MD#5差戻し（P1）：Plan**文字**が同じなだけでは「同じ提案」と
    みなさない。`plan_actionable_signature()`（Plan・対象周・給油量）で比較する。
    pending B (target_lap=6) に対し再計算が新しいB (target_lap=7) を作った場合も
    無効化する——古いpendingへの「はい」が現在の中身と違う内容を合意化するのを防ぐ。
    合意済みで凍結された`active_decision_plan`はこの対象**外**——一度合意したPlanの
    実行内容は途中で動かさない（凍結の意味そのもの）。実行安全条件が後で崩れた場合は
    別IDの変更提案／cancelで扱う（未実装・次段の課題）。

    Returns `(strategy_options, strategy_options_decision_sent, strategy_options_box_call_sent,
    pending_strategy_proposal, strategy_options_proposal_sent)`.
    """
    if not (verdict.get('available') and isinstance(verdict.get('options'), dict)):
        # 入力不足：更新したふりをしない。全部そのまま返す。
        return (strategy_options, strategy_options_decision_sent, strategy_options_box_call_sent,
                pending_strategy_proposal, strategy_options_proposal_sent)
    new_options = verdict['options']
    new_plan = new_options.get('selected_plan')
    new_plan_detail = new_options.get('plan_' + str(new_plan).lower()) if new_plan else None
    new_signature = plan_actionable_signature({
        'selected_plan': new_plan,
        'target_lap': (new_plan_detail or {}).get('target_lap'),
        'add_fuel_l': (new_plan_detail or {}).get('add_fuel_l'),
        'set_fuel_l': (new_plan_detail or {}).get('set_fuel_l'),
        # ★2026-09-17 Codex MD#7差戻し（P1-1）：この推薦側signatureが
        #   `evidence_snapshot_id`/`conditions`を欠いたままだと、pending側
        #   （`build_strategy_decision()`が両方を埋めて作る）と常に不一致になり、
        #   同じ根拠のままの再計算でもpendingが毎回破棄されていた。
        #   `plan_conditions_from_options()`で同じソース（options自体）から
        #   同じ組み立て方でconditionsを再構築し、snapshot_idも載せる——
        #   pending側と同じ根拠が生む同じsignatureを保証する。
        'evidence_snapshot_id': new_options.get('snapshot_id'),
        'conditions': plan_conditions_from_options(new_options, new_plan),
    })
    decided_plan = (active_decision_plan or {}).get('selected_plan')
    if (strategy_options_decision_sent and decided_plan is not None
            and new_plan != decided_plan):
        strategy_options_decision_sent = False
        strategy_options_box_call_sent = False
    if (strategy_options_proposal_sent and isinstance(pending_strategy_proposal, dict)
            and new_signature != plan_actionable_signature(pending_strategy_proposal)):
        pending_strategy_proposal = None
        strategy_options_proposal_sent = False
    return (new_options, strategy_options_decision_sent, strategy_options_box_call_sent,
            pending_strategy_proposal, strategy_options_proposal_sent)


def early_pit_declaration_outstanding(declaration, *, state, race_instance_id, session_num,
                                      driver_pit_sequence, current_lap):
    """WO-019: the Plan record a Driver early-pit declaration invalidated, while that
    declaration still describes the next pit visit; otherwise ``None``.

    A declaration ("pit this lap") is outstanding only for the same race/session, before
    any further pit visit completed, from the declared lap through the next lap (pit entry
    may fall on either side of the S/F line), and while the record is still the
    ``driver_early_pit_declared`` terminal with no pit bound to it and no newer active Plan.
    """
    if not isinstance(declaration, dict) or state is None:
        return None
    if (declaration.get('race_instance_id'), declaration.get('session_num')) != (
            race_instance_id, session_num):
        return None
    if declaration.get('driver_pit_sequence') != driver_pit_sequence:
        return None
    declared_lap = declaration.get('lap')
    if (not isinstance(current_lap, int) or isinstance(current_lap, bool)
            or not isinstance(declared_lap, int) or isinstance(declared_lap, bool)
            or not declared_lap <= current_lap <= declared_lap + 1):
        return None
    record = state.plan_records.get(declaration.get('decision_id'))
    if (record is None or record.phase != 'invalidated'
            or record.invalidated_reason != 'driver_early_pit_declared'
            or record.terminal_pit_event_id is not None):
        return None
    if plan_lifecycle_mod.active_plan_view(state) is not None:
        return None
    return record


def align_post_service_target(strategy_options, authority_inputs, *, current_lap,
                              snapshot_prefix='recalc:post_service:'):
    """WO-019: a Plan A recomputed after a refuelling stop (``recalc:post_service``) is
    committed only at a lap the BOX execution authority can reach from the SAME fresh frame.
    WO-020 P0: the opening registration passes ``snapshot_prefix='initial:'`` so the
    automatically generated opening Plan A follows the same contract before it is registered
    and announced; otherwise a no-pit race latches a target/set the authority rejects on every
    lap (BOX never issued). The decision-commit call stays post-service only, so a registered
    opening Plan is never re-targeted later.

    `strategy_options` counts fuel to the start of the target lap; `fixed_target_authority`
    requires completing it before pit entry, and judges the frozen set amount against the total
    need. For these automatic candidates only, take the latest lap at or before the candidate the
    authority accepts WITH its own frozen set amount, and that add/set (total need from the
    current tank). Never reuses a pre-stop target or amount; no safety check is relaxed.
    Other recalculations, B/C and driver-requested targets are not touched here.
    Returns ``(options, detail_or_None)``; unchanged when the candidate already passes as-is
    (target and frozen set) or nothing is provable.
    """
    if not isinstance(strategy_options, dict) or not str(
            strategy_options.get('snapshot_id') or '').startswith(snapshot_prefix):
        return strategy_options, None
    plan_a = strategy_options.get('plan_a') or {}
    target = plan_a.get('target_lap')
    if not isinstance(target, int) or not isinstance(current_lap, int) or authority_inputs is None:
        return strategy_options, None
    for candidate in range(target, current_lap, -1):
        check = fixed_target_authority_mod.evaluate(authority_inputs, candidate)
        # The amount is frozen into the Plan, so the authority must also accept it frozen.
        if not (check.get('available') and fixed_target_authority_mod.evaluate(
                authority_inputs, candidate, frozen_set=check['set_fuel_l']).get('available')):
            continue
        if candidate == target and plan_a.get('set_fuel_l') == check['set_fuel_l'] \
                and fixed_target_authority_mod.evaluate(authority_inputs, target,
                                                        frozen_set=plan_a.get('set_fuel_l')).get('available'):
            return strategy_options, None
        aligned = dict(strategy_options)
        aligned['plan_a'] = dict(plan_a, target_lap=candidate,
                                 target_in_laps=candidate - current_lap,
                                 add_fuel_l=round(check['add_fuel_l'], 3),
                                 set_fuel_l=check['set_fuel_l'],
                                 fuel_at_stop_l=round(check['entry_fuel_lower_bound_l'], 3),
                                 authority_aligned_from_target_lap=target,
                                 authority_aligned_from_set_fuel_l=plan_a.get('set_fuel_l'))
        return aligned, {'snapshot_id': strategy_options.get('snapshot_id'), 'from_target_lap': target,
                         'from_set_fuel_l': plan_a.get('set_fuel_l'),
                         'target_lap': candidate, 'add_fuel_l': aligned['plan_a']['add_fuel_l'],
                         'set_fuel_l': check['set_fuel_l'],
                         'source_frame_sequence': authority_inputs.get('source_frame_sequence')}
    return strategy_options, None


def decide_plan_at_target(strategy_options, *, current_lap, current_fuel_l,
                          avg_fuel_per_lap_l, pit_now_forecast, pit_next_lap_forecast,
                          relative_pace_advantage_s, options_mod,
                          battle_context=None, car_on_pitroad_all=None,
                          fuel_save_recent_l_per_lap=None, position_forecasts=None,
                          comparison_source=None, fuel_state=None, advice_authority_inputs=None):
    """Fresh same-source A/B/C comparison; no conditions-only C priority.

    Physical exit rank is advice at each candidate's stop, not a promise of
    undercut success or a pit-cycle/final position. Missing forecasts keep A.
    Existing fuel authority and Driver acceptance still own execution.
    """
    live_conditions = derive_plan_c_live_conditions(
        battle_context=battle_context,car_on_pitroad_all=car_on_pitroad_all,
        pit_now_forecast=pit_now_forecast,pit_next_lap_forecast=pit_next_lap_forecast)
    comparison = options_mod.compare_position_strategies(strategy_options,
        current_lap=current_lap,forecasts=position_forecasts,source=comparison_source,
        relative_pace_advantage_s=relative_pace_advantage_s,
        fuel_save_recent_l_per_lap=fuel_save_recent_l_per_lap,
        rival_pitted_first=live_conditions['rival_pitted_first'],clean_air=live_conditions['clean_air'],
        fuel_state=fuel_state,authority_inputs=advice_authority_inputs)
    return dict(available=True,selected_plan=comparison['selected_plan'],reason=comparison['reason'],
        decision_id='%s:decision-lap:%s' % (strategy_options.get('snapshot_id'),current_lap),
        position_comparison=comparison,plan_b_evidence=comparison.get('plan_b_evidence'),
        plan_c_evidence=comparison.get('plan_c_evidence'),pit_cycle_position_used=False)


def plan_conditions_from_options(options, selected_plan):
    """Reconstruct the Plan-specific key conditions dict PURELY from an
    `options`/`strategy_options` snapshot — no `battle_context` or other live
    parameter required.

    ★2026-09-17 Codex MD#7差戻し（発見）：`build_strategy_decision()`と
    `sync_desktop_strategy_options()`が別々にconditionsを組み立てていた
    （前者はdecision-lock時点の`option_decision`/`battle_context`から、
    後者は何も渡さず常にNoneのまま）。新しい推薦側のsignatureが常に
    `conditions=None`になり、pending側の実conditionsと**必ず**不一致になって
    いた——毎回の再計算でpendingが無条件に破棄され、B/Cは一度もDriverへ
    届く前に消えていた。

    `reevaluate_plans()`は`rebuilt['plan_b_evidence']`/`rebuilt['plan_c_evidence']`
    へ、判定に使った生条件（`decide_plan_b`の`relative_pace_advantage_s`・
    `conditions_met.rejoin_clear`、`decide_plan_c`の`conditions_met`）を
    そのまま載せている——`options`（＝strategy_options）だけから、
    `decide_at_plan_a`/`decide_plan_c`をもう一度呼ばずに再構築できる。
    この関数を`build_strategy_decision()`と`sync_desktop_strategy_options()`の
    **両方**が呼ぶことで、同じ根拠なら必ず同じconditionsになることを保証する。
    """
    if not isinstance(options, dict) or selected_plan not in ('B', 'C'):
        return None
    if selected_plan == 'C':
        evidence = options.get('plan_c_evidence')
        return (evidence or {}).get('conditions_met') if isinstance(evidence, dict) else None
    evidence = options.get('plan_b_evidence')
    if not isinstance(evidence, dict):
        return None
    met = evidence.get('conditions_met') if isinstance(evidence.get('conditions_met'), dict) else {}
    return {
        'fuel_window_open': (options.get('plan_b') or {}).get('fuel_window_open'),
        'relative_pace_advantage_s': evidence.get('relative_pace_advantage_s'),
        # ★同時に修正：旧コードは存在しない'rejoin_not_worse'キーを読んでいたため
        #   常にNoneだった。decide_plan_b()の実フィールド名は'rejoin_clear'。
        'rejoin_not_worse': met.get('rejoin_clear'),
    }


def build_strategy_decision(strategy_options, option_decision, *, lap, class_pos,
                            cur_snum, race_instance_id, battle_context=None):
    """Build the frozen plan record for what `decide_plan_at_target()` picked,
    and say whether it may be promoted immediately or must be proposed first.

    ★2026-09-16 Codex MD#4差戻し（P1-2・P1-3）:

    P1-2: 以前はB/Cも含め、decision-lock相当の箇所がここで即座に`active_decision_id`/
    `active_decision_plan`へ昇格し、'strategy_plan_decision'という「決定済み」の無線を
    直接broadcastしていた。Desktopには既に`session-strategy-state.js`の
    `pending_proposal`/`PW_JUDGE`という提案→合意状態機械があるのに、Bridgeはそれを
    一切通さず、Driverが実際に合意する前に「決定済み」として扱っていた。
    ここではPlan A（変更を伴わない既定Plan）だけ即座に確定（'commit'）してよく、
    B/C（変更の提案）は必ず'propose'——呼び出し側は`active_decision_id`/`plan`を
    まだ更新せず、Driver合意（新設の`strategy_decision_response`コマンド経由）を
    待ってから昇格させる。

    P1-3: 同じPlan文字（例えばB）でも、再計算のたびにtarget_lap/set_fuel_l/根拠が
    変わり得る。box call・pit outcome・summaryが後から読む値はこの関数が返す
    **凍結された**`plan`レコードであり、その後`strategy_options`（最新の計算推薦、
    変わり続ける）が動いても、この`plan`レコード自体は変わらない。

    Returns {'mode': 'commit' | 'propose', 'plan': {...}}.
    """
    selected = option_decision.get('selected_plan') or 'A'
    plan = strategy_options.get('plan_' + selected.lower()) or {}
    # ★2026-09-17 Codex MD#7差戻し：Cは`option_decision.plan_c_evidence`
    #   （decision-lock直前に現在frameの証拠で再検証した、`decide_plan_at_target`の
    #   出力——P1-1の鮮度修正そのもの）を使う。Bは以前`battle_context`から直接
    #   読んでいたが、`decide_plan_b()`の評価結果自体（`evidence.relative_pace_advantage_s`）
    #   を使う方が自己完結し、かつ`plan_conditions_from_options()`（後で
    #   sync_desktop_strategy_optionsが同じPlanについて再構築する時に使う関数）と
    #   同じソースを指す——両者が同じ根拠から出発することを保証する。
    #   旧実装は存在しない'rejoin_not_worse'キーを読んでおり常にNoneだった
    #   （実フィールド名は'rejoin_clear'）。
    if selected == 'C':
        conditions = (option_decision.get('plan_c_evidence') or {}).get('conditions_met') \
            if isinstance(option_decision.get('plan_c_evidence'), dict) else None
    elif selected == 'B':
        _b_evidence = option_decision.get('plan_b_evidence')
        _b_met = (_b_evidence or {}).get('conditions_met') if isinstance(_b_evidence, dict) else {}
        conditions = {
            'fuel_window_open': (strategy_options.get('plan_b') or {}).get('fuel_window_open'),
            'relative_pace_advantage_s': (_b_evidence or {}).get('relative_pace_advantage_s'),
            'rejoin_not_worse': (_b_met or {}).get('rejoin_clear'),
        } if isinstance(_b_evidence, dict) else None
    else:
        conditions = None
    evidence_snapshot_id = strategy_options.get('snapshot_id')
    record = {
        'selected_plan': selected,
        'reason': option_decision.get('reason'),
        'decided_at_lap': int(lap) if isinstance(lap, (int, float)) else None,
        'entry_class_position': class_pos if isinstance(class_pos, int) else None,
        'target_lap': plan.get('target_lap'),
        'add_fuel_l': plan.get('add_fuel_l'),
        'set_fuel_l': plan.get('set_fuel_l'),
        'session_num': cur_snum,
        'conditions': conditions,
        # ★2026-09-17 Codex MD#6差戻し（P1）：`plan_actionable_signature()`は文字＋
        #   対象周／給油量だけでは足りない——targetとfuelが同じままpace優位やclean air等の
        #   *根拠*だけ変わった場合を区別できなかった。`evidence_snapshot_id`
        #   （この提案を計算したrecalculationのsnapshot_id）をsignatureへ含める。
        'evidence_snapshot_id': evidence_snapshot_id,
        # ★同P1：以前はacceptedへ昇格した時、この時点の`strategy_options`ではなく
        #   **昇格処理時点で変動し得るlive変数**をplan_snapshotとしてSession Race State
        #   へ保存していた。Driverが合意したのはこの瞬間の根拠であって、後から動いた
        #   ものではない——ここで丸ごと凍結し、accepted昇格はこのコピーだけを使う。
        'options_snapshot': copy.deepcopy(strategy_options),
    }
    # ★2026-09-17 Codex MD#9再差戻し（残件）：`decision_id`は`decide_at_plan_a()`が
    #   `<snapshot_id>:decision-lap:<lap>`という**内容を一切見ない**文字列として早期に
    #   割り当てていた。この外側の決定ロック（`poll_iracing()`内、本関数の呼び出し元）は
    #   `_proposal_suppressed`（拒否済みsignatureと一致）の間、`strategy_options_decision_sent`
    #   /`strategy_options_proposal_sent`のどちらも立たないため**毎frame再実行**され、
    #   `battle_context`の変化で`conditions`（rejoin_clear・relative_pace_advantage_s等）が
    #   frameごとに変わり得るのに、`decision_id`はsnapshot_id＋lapが同じままなので**同一**に
    #   なっていた（Codex実測：signatureが異なるのに同一decision_idを確認）。
    #   `decision_id`は採点・学習（pit outcome→次回提案）を結ぶ判断内容のキーであり、
    #   `dispatch_id`（配送試行の識別・別関心事）で代用できない。ここで`decision_id`を
    #   **この関数が組み立てた最終contentそのもの**（plan_actionable_signature()と同じ
    #   6要素）から導出し直す——同じ内容なら同じID、内容が変われば必ず別IDになる。
    #   人間が読める接頭辞（snapshot_id・lap）は保つが、識別性は中身のhashが担う。
    _sig = plan_actionable_signature(dict(record, selected_plan=selected))
    _sig_hash = hashlib.sha1(
        repr(_sig).encode('utf-8')).hexdigest()[:12]
    # ★2026-09-17 MD#9残件：同じ内容（同じsig）が別レースで再現しても衝突しない
    #   よう、レース固有ID（`resolve_race_instance_id()`）を先頭に含める。同じ
    #   レース内で同じ内容の再提案は引き続き同じdecision_id（dispatch_idが試行を
    #   区別する）。
    record['decision_id'] = '%s:%s:decision-lap:%s:sig-%s' % (
        race_instance_id, str(evidence_snapshot_id)+':origin-'+canonical_mod.PROCESS_EPOCH, lap, _sig_hash)
    return {'mode': 'commit' if selected == 'A' else 'propose', 'plan': record}


def plan_actionable_signature(plan_record):
    """The 'what would actually happen' part of a plan record — used to tell
    whether two proposals for the SAME Plan letter are actually the same
    proposal, or a materially different one dressed in the same letter.

    ★2026-09-16 Codex MD#5差戻し（P1）：`sync_desktop_strategy_options()`以前は
    Plan文字（'B' vs 'B'）だけで「同じ提案」とみなしていた。反例：pending B
    (target_lap=6, set_fuel_l=20) に対し、再計算が新しいB (target_lap=7) を作っても
    文字が同じなので古いpendingがそのまま残り、Driverが古い内容へ「はい」と言うのを
    許してしまう。ここでは対象周・給油量というactionableな中身まで比較する。

    ★2026-09-17 Codex MD#6差戻し（P1）：4要素だけでは、target/fuelが同じまま
    *根拠*（pace優位・rejoin予測・clean air・rival pitted first・fuel save達成）が
    変わった場合を見逃す——実行内容は同じでも、その実行を選んだ理由が変わったのは
    「同じ提案」ではない。`evidence_snapshot_id`（この提案を生んだ再計算のID）と
    `conditions`（Plan別の主要条件、`build_strategy_decision()`が記録）まで含める。
    `conditions`は辞書のため、キー順に依存しないタプルへ正規化してから比較する。
    """
    if not isinstance(plan_record, dict):
        return None
    conditions = plan_record.get('conditions')
    conditions_key = (tuple(sorted(conditions.items())) if isinstance(conditions, dict)
                       else None)
    return (plan_record.get('selected_plan'), plan_record.get('target_lap'),
            plan_record.get('add_fuel_l'), plan_record.get('set_fuel_l'),
            plan_record.get('evidence_snapshot_id'), conditions_key)


def remember_declined_signature(declined_plan_signatures, signature):
    """Record a declined actionable signature so the SAME content is not
    re-proposed every frame while conditions stay unchanged.

    ★2026-09-16 Codex MD#5差戻し（P1）：`resolve_strategy_proposal()`のdeclinedは
    それまで`pending_strategy_proposal`をNoneに戻すだけで、「何を拒否されたか」の記憶が
    無かった。条件が変わっていない次frameに、decision-lockが同じB/Cを再提案でき、
    Driverの拒否を無視した無線反復を生んでいた。ここは拒否済みsignatureを覚え、
    `is_signature_declined()`が同じsignatureの再提案を止める——単なるframe経過では
    解除されず、signature自体（対象周・給油量等）が実際に変われば自動的に対象外になる
    （＝「条件の意味ある変化」で解ける）。上限20件で単純に古い順から捨てる
    （無限に肥大させない、セッション内の実用上十分な件数）。
    """
    if signature is None:
        return declined_plan_signatures
    existing = [s for s in declined_plan_signatures if s != signature]
    return (existing + [signature])[-20:]


def is_signature_declined(declined_plan_signatures, signature):
    return signature is not None and signature in (declined_plan_signatures or [])


def resolve_race_instance_id(info, fallback_id=None):
    """Derive a race-instance identifier that stays stable for the SAME
    joined race (across Practice/Qualify/Race) and is guaranteed to differ
    for a DIFFERENT race — even when SessionNum, lap, and Plan conditions
    happen to repeat.

    ★2026-09-17 MD#9残件（Codex実測①）：`decision_id`は
    `<evidence_snapshot_id>:decision-lap:<lap>:sig-<hash>`まで内容を反映するよう
    直したが、`evidence_snapshot_id`自体が`recalc:<reason>:<session_num>:<lap>`
    ——`session_num`は週末内のPractice/Qualify/Race番号でしかなく、**別レース**でも
    同じ値を取り得る。同じ周・同じPlan条件が別レースで再現すれば、decision_id全体が
    一致し、Desktop台帳（decision_idで既存レコードを引き当てる）とサーバー正本
    （`PRIMARY KEY (owner_key, decision_id)`）が別レースの判断・結果を同一レコードへ
    混ぜてしまう。

    ★2026-09-17 MD#9再々差戻し（Codex実測②）：初版は`SubSessionID`／`SessionID`が
    両方取れない時、**bridgeプロセスの起動ごとに一意**な定数へフォールバックしていた。
    同じプロセスを起動したまま（オフライン／プライベートlobbyのように権威あるIDが
    存在しない環境で）別レースへ移ると、フォールバック値は同じプロセス起動IDのまま
    変わらず、decision_idが別レースで衝突する反例をCodexが再現した。

    フォールバックは呼び出し側が**セッション境界のたびに作り直す**値
    （`race_instance_fallback_id`、`_session_scoped_reset_values()`がSessionNum変更／
    signature変更の両リセット経路で毎回新しく発行する）を`fallback_id`として渡す
    契約に変更した——これにより、権威あるIDが無い環境でも「別レースへ移る＝SessionNum
    が変わる＝新しいfallback」が保証される（同一レース内のP/Q/R境界も含め、
    セッション境界でリセットされる他の全状態と同じ規律）。

    優先順位：`SubSessionID`（同じ参加中はP/Q/Rを通じて安定・別の参加では必ず別値）
    → `SessionID`（ホストセッションID、プライベートlobby等の次善）→ 呼び出し側が渡す
    セッション境界フォールバック（iRacingから権威あるIDが一切取れない時のみ使う）。
    """
    sub = info.get('sub_session_id') if isinstance(info, dict) else None
    if isinstance(sub, int) and sub > 0:
        return 'sub:%d' % sub
    weekend_sid = info.get('weekend_session_id') if isinstance(info, dict) else None
    if isinstance(weekend_sid, int) and weekend_sid > 0:
        return 'sid:%d' % weekend_sid
    return 'fallback:%s' % (fallback_id or 'unset')


PROPOSAL_DELIVERY_OUTCOMES = frozenset({
    'audible', 'audible_completed', 'dropped_before_audible', 'audible_interrupted', 'suppressed_by_user'})


def apply_proposal_delivery(pending_strategy_proposal, strategy_options_proposal_sent,
                            proposal_delivery_state, report):
    """Apply one Desktop delivery report to the pending Bridge proposal.

    ★2026-09-17 Codex MD#8差戻し（P1）：Bridgeは`broadcast()`がWebSocketキューへ
    `DISPATCHED`しただけで`strategy_options_proposal_sent=True`にしていた。
    Desktopは発話前drop・precheck stale・voice off では`onSpoken`を呼ばず、
    発話開始後の中断ではlocal pendingを取り消すが、**いずれもBridgeへ結果を返して
    いなかった**。MD#7でsignature同期を直した結果「条件が同じなら再計算でpendingを
    維持する」が正しく効くようになったため、「次の再計算で自然に無効化される」は
    もはや成立しない——Bridgeはproposal_sentのまま再送せず、Desktopには合意可能な
    pendingが無い、という**両者が固まる**状態になる。

    そこで配送を`dispatched/inflight → audible → accepted|declined`として明示する。
    この関数はDesktopからの配送結果1件を適用する。

    - `audible`：実際にDriverの耳へ届いた。pendingを維持し、状態だけ'audible'へ。
      ここで初めて「提示済み」が確定する（それ以前はinflight＝送っただけ）。
      delivery_stateは`None/'inflight' → 'audible' → 'audible_completed'`の
      単調（後退しない）前進——既に'audible_completed'まで進んだ後に届く
      この同dispatchの'audible'遅延再送（outboxがackを受け取れなかった）は、
      ACKのみ返す冪等no-opで、確定済みのdelivery_stateを後退させない
      （Codex独立反証「owner同dispatch順序」）。
    - `audible_completed`（WO015）：'audible'の後に最後まで正常に鳴り終えた確証的な
      追加事実。ACK・Driver合意・Plan実行のいずれでもない——pending/sentは一切
      変更しない（再武装しない）。delivery_state自体は`'audible_completed'`へ進む
      ——以前はここでdelivery_stateを不変で返していたため、ACKした瞬間に確定
      事実が捨てられ、同じprocessのどこからも読み返せなかった（残条件群#3）。
      この同dispatchの`'audible'`をまだ確認していない状態（None/'inflight'）で
      `audible_completed`が来た場合は、再接続中の再送が入れ替わった等の順序
      不整合であり新たな確定事実ではない——fail-closedで`'stale'`とし、
      delivery_stateは書き換えない（Desktopのoutboxは'audible'もackまで再送
      し続けるため、正しい順序の報告は後から必ず届く）。
    - `dropped_before_audible` / `audible_interrupted` / `suppressed_by_user`：
      届かなかった、または最後まで聞けていない。pendingとsentを**解除（再武装）**し、
      条件が現在も有効なら次のdecision-lockが同じ内容を再提案できるようにする。
      拒否ではないので`declined_plan_signatures`には何も記録しない。

    session＋decision IDの一致は`resolve_strategy_proposal()`と同じfail-closed規律で
    要求する——確認できない配送結果で現在の保留提案を壊さない。

    Returns `(pending, sent, delivery_state, outcome)` where `delivery_state`
    is `None` | `'inflight'` | `'audible'` | `'audible_completed'`, and
    `outcome` is 'audible' | 'audible_completed' | 'released' | 'stale' | 'no_match'.
    """
    if not isinstance(pending_strategy_proposal, dict) or not pending_strategy_proposal.get('decision_id'):
        return (pending_strategy_proposal, strategy_options_proposal_sent,
                proposal_delivery_state, 'no_match')
    if report.get('decision_id') != pending_strategy_proposal.get('decision_id'):
        return (pending_strategy_proposal, strategy_options_proposal_sent,
                proposal_delivery_state, 'stale')
    _pending_session = pending_strategy_proposal.get('session_num')
    _report_session = report.get('session_num')
    if (not isinstance(_pending_session, int) or not isinstance(_report_session, int)
            or _pending_session != _report_session):
        return (pending_strategy_proposal, strategy_options_proposal_sent,
                proposal_delivery_state, 'stale')
    # ★2026-09-17 Codex MD#9チェック差戻し（P1-1）：decision_idは
    #   `<snapshot_id>:decision-lap:<lap>`という決定論的な文字列なので、配送に失敗して
    #   解除した後、同じ周・同じsnapshotで再提案すると**まったく同じdecision_id**になる。
    #   そのため「切断中に溜まっていた1回目の失敗通知」が再接続で遅れて届くと、
    #   2回目に**実際に聞こえて成立している**提案をそのまま解除できた（Codex反例で再現）。
    #   session＋decision IDでは配送**試行**を区別できない——Bridgeがdispatchのたびに
    #   発行する`dispatch_id`の一致を要求する。欠落・不一致はstale（fail-closed）。
    _pending_dispatch = pending_strategy_proposal.get('dispatch_id')
    _report_dispatch = report.get('dispatch_id')
    if (not isinstance(_pending_dispatch, str) or not isinstance(_report_dispatch, str)
            or _pending_dispatch != _report_dispatch):
        return (pending_strategy_proposal, strategy_options_proposal_sent,
                proposal_delivery_state, 'stale')
    _outcome = report.get('outcome')
    if _outcome not in PROPOSAL_DELIVERY_OUTCOMES:
        return (pending_strategy_proposal, strategy_options_proposal_sent,
                proposal_delivery_state, 'stale')
    if _outcome == 'audible':
        # ★WO015（独立反証「owner同dispatch順序」修復）：Desktopのoutboxはackが
        # 返るまで報告を再送する。'audible'のackが切断等で失われている間に
        # 'audible_completed'の方が先に（正しい順序で）届いて確定していると、
        # その後届く'audible'の遅延再送をそのまま適用するとdelivery_stateが
        # 'audible_completed'から'audible'へ後退する（Codex実測反例）。
        # delivery_stateはこのdispatchの中で単調——一度completedへ進んだら
        # 'audible'の再送はACKのみ返す冪等no-opで、state自体は後退させない。
        if proposal_delivery_state == 'audible_completed':
            return pending_strategy_proposal, True, 'audible_completed', 'audible'
        return pending_strategy_proposal, True, 'audible', 'audible'
    if _outcome == 'audible_completed':
        # ★WO015（残条件群#3「proposal completed owner receipt未接続」修復）：
        #   completed証拠がこの同dispatchの'audible'より前に来るのは、再接続中の
        #   再送が入れ替わった等の順序不整合であり、新たな確定事実ではない
        #   （Desktopのoutboxは'audible'もackまで再送し続けるため、正しい順序の
        #   報告は後から必ず届く）——fail-closedでstaleとし、ここではdelivery_state
        #   を書き換えない。
        if proposal_delivery_state not in ('audible', 'audible_completed'):
            return (pending_strategy_proposal, strategy_options_proposal_sent,
                    proposal_delivery_state, 'stale')
        # 確証的な追加事実のみ；既に提示済みのpendingを再武装も取り消しもしない
        # （ACK・Driver合意・Plan実行のいずれでもない）。以前はdelivery_stateを
        # 不変で返していたため、この確定事実はACKされた瞬間に捨てられ、同じ
        # processのどこからも読み返せなかった。'audible_completed'という区別
        # できる値として保持し、ACKだけで完成にしない。
        return pending_strategy_proposal, strategy_options_proposal_sent, 'audible_completed', 'audible_completed'
    # 届かなかった／最後まで聞けなかった：再武装する。
    return None, False, None, 'released'


def resolve_strategy_proposal(pending_strategy_proposal, response):
    """Apply one desktop decision-response to a pending Bridge proposal.

    ★2026-09-16 Codex MD#4差戻し（P1-2）：Driverの合意は、それが**今まさに保留中の
    その提案**に対する応答である時だけ意味を持つ。`decision_id`が一致しない応答
    （＝この提案が既に別の再計算で差し替わった後に届いた古い応答、または無関係な
    提案への応答）は 'stale' として無視し、古い提案を今の合意として扱わない。

    ★2026-09-17 Codex MD#6差戻し（P1）：`decision_id`だけでは足りない——セッション
    境界（再起動・SessionNum変化）を跨いだ遅延応答が、たまたま同じ文字列の
    decision_idを持つ別セッションの提案として誤って適用され得る。`session_num`も
    一致を要求する（応答側が省略した/不明な場合は従来どおりdecision_idだけで判定し、
    未対応の呼び出し元を壊さない——ただし双方が分かる時は必ず一致させる）。

    Returns (still_pending_proposal, promoted_plan, outcome, declined_signature)
    where `outcome` is 'accepted' | 'declined' | 'stale' | 'no_match'.
    `promoted_plan` is the frozen plan dict to install as `active_decision_plan`,
    set only on 'accepted'. `declined_signature`（P1・declined再送抑止）は
    'declined' の時だけ、この提案の`plan_actionable_signature()`を返す——
    呼び出し側はこれを記憶し、同じ内容の再提案を抑止する。
    """
    if not isinstance(pending_strategy_proposal, dict) or not pending_strategy_proposal.get('decision_id'):
        return pending_strategy_proposal, None, 'no_match', None
    if response.get('decision_id') != pending_strategy_proposal.get('decision_id'):
        return pending_strategy_proposal, None, 'stale', None
    # ★2026-09-17 Codex MD#7差戻し（P1-2）：以前は両側にsession_numがある時だけ
    #   比較し、どちらかが省略／不明ならdecision_idだけで'accepted'まで通していた。
    #   これは「未対応の呼び出し元を壊さない」ための後方互換だったが、この新しい
    #   提案→合意コマンドではDesktop側の実装は既にsession_numを運ぶ契約——
    #   欠落・型不正・不一致のいずれも「一致を確認できない」であり、fail-closedで
    #   'stale'として拒否する。同一session・同一decision_idの両方が確認できた
    #   時だけ次のaccepted/declined判定へ進む。
    _pending_session = pending_strategy_proposal.get('session_num')
    _response_session = response.get('session_num')
    if (not isinstance(_pending_session, int) or not isinstance(_response_session, int)
            or _pending_session != _response_session):
        return pending_strategy_proposal, None, 'stale', None
    # ★2026-09-17 Codex MD#9チェック差戻し（P1-1）：応答も配送試行で区別する。
    #   同一decision_idが再提案され得る以上、前の試行に対する遅延応答を今の提案への
    #   合意として昇格させない。
    _pending_dispatch = pending_strategy_proposal.get('dispatch_id')
    _response_dispatch = response.get('dispatch_id')
    if (not isinstance(_pending_dispatch, str) or not isinstance(_response_dispatch, str)
            or _pending_dispatch != _response_dispatch):
        return pending_strategy_proposal, None, 'stale', None
    if response.get('accepted') is True:
        return None, pending_strategy_proposal, 'accepted', None
    return None, None, 'declined', plan_actionable_signature(pending_strategy_proposal)


_pending_strategy_decision_responses = []

# WO-006: Desktop requests are only transport input.  The poll thread is the
# single consumer and the only place allowed to touch canonical Plan state.
_pending_historical_settlements = []

def _queue_historical_settlement(value):
    if isinstance(value,dict):_pending_historical_settlements.append(copy.deepcopy(value))

_pending_box_delivery_reports = []

def _queue_box_delivery_report(report):
    if isinstance(report, dict):
        _pending_box_delivery_reports.append(dict(report))

def _consume_box_delivery_reports():
    result = list(_pending_box_delivery_reports)
    _pending_box_delivery_reports.clear()
    return result

_pending_driver_plan_commands = []


def _queue_driver_plan_command(command):
    global _pending_driver_plan_commands
    if isinstance(command, dict):
        _pending_driver_plan_commands.append(dict(command))


def _consume_driver_plan_commands():
    global _pending_driver_plan_commands
    value = _pending_driver_plan_commands
    _pending_driver_plan_commands = []
    return value


_last_committed_canonical=None
_canonical_publications={}
def _remember_canonical_publication(snapshot):
    global _last_committed_canonical
    _last_committed_canonical=copy.deepcopy(snapshot)
    _canonical_publications[snapshot['snapshot_id']]=snapshot
    while len(_canonical_publications)>128:_canonical_publications.pop(next(iter(_canonical_publications)))

def _canonical_ref_error(command):
    if not isinstance(command,dict):return 'malformed_canonical_reference'
    epoch=command.get('bridge_process_epoch');sid=command.get('canonical_snapshot_id');seq=command.get('canonical_snapshot_sequence')
    if not isinstance(epoch,str) or not epoch or not isinstance(sid,str) or not sid or not isinstance(seq,int) or isinstance(seq,bool) or seq<1:return 'malformed_canonical_reference'
    return None

def _command_canonical_error(command):
    malformed=_canonical_ref_error(command)
    if malformed:return malformed
    if command.get('bridge_process_epoch')!=canonical_mod.PROCESS_EPOCH:return 'bridge_process_epoch_mismatch'
    s=_canonical_publications.get(command.get('canonical_snapshot_id'))
    if s is None or command.get('canonical_snapshot_sequence')!=s['snapshot_sequence']:return 'canonical_snapshot_unavailable'
    if command.get('race_instance_id')!=s['race_instance_id'] or command.get('session_num')!=s['session_num']:return 'scope_mismatch'
    active=s['lifecycle']['active']
    if not s['telemetry_available'] or active is None:return 'canonical_authority_unavailable'
    if command.get('expected_decision_id')!=active['decision_id'] or command.get('expected_revision')!=active['revision']:return 'canonical_active_mismatch'
    return None

def apply_driver_plan_command(state, ledger, command, *, race_facts_snapshot,
                              current_lap=None, laps_total=None,
                          authority_inputs=None, execution_gate=None, canonical_required=False):
    """Pure production command consumer used by ``poll_iracing`` and replay.

    Returns ``(state, ledger, ack, recalculate)``.  Only a first successful
    transition asks the caller to queue recalculation.
    """
    if canonical_required:
        error=_canonical_ref_error(command)
        if not error:error='bridge_process_epoch_mismatch' if command.get('bridge_process_epoch')!=canonical_mod.PROCESS_EPOCH else None
        if not error:
            if command.get('_reason_only') and (not isinstance(command.get('command_id'),str) or not command.get('command_id') or not isinstance(command.get('reason_event_id'),str) or not command.get('reason_event_id')):
                error='malformed_reason_reference'
            elif command.get('_reason_only'):
                prior=driver_plan_command_mod.prior_ack(ledger,command.get('command_id'))
                error=None if prior and all(command.get(k)==prior.get(k) for k in ('bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence')) else 'canonical_reason_reference_mismatch'
            else:
                _,delivery,_=driver_plan_command_mod.classify_delivery(ledger,command)
                if delivery not in ('retry','collision'):error=_command_canonical_error(command)
        if error:
            ack={'type':'driver_plan_command_ack','command_id':command.get('command_id'),
                 'intent':'reason' if command.get('_reason_only') else command.get('intent'),'race_instance_id':command.get('race_instance_id'),
                 'session_num':command.get('session_num'),'decision_id':command.get('expected_decision_id'),
                 'expected_revision':command.get('expected_revision'),'outcome':'scope_mismatch' if error=='scope_mismatch' else 'rejected',
                 'result_revision':None,'lifecycle_phase':None,'reason':error}
            if command.get('_reason_only'):ack['reason_event_id']=command.get('reason_event_id')
            return state,ledger,ack,False
    race_id = (race_facts_snapshot or {}).get('race_instance_id')
    session_num = (race_facts_snapshot or {}).get('session_num')
    ledger = driver_plan_command_mod.ensure_scope(ledger, race_id, session_num)

    if isinstance(command, dict) and command.get('_reason_only') is True:
        command_id = command.get('command_id')
        decision_id = command.get('expected_decision_id')
        ledger, outcome = driver_plan_command_mod.link_reason(
            ledger, command_id=command_id, race_instance_id=command.get('race_instance_id'),
            session_num=command.get('session_num'), decision_id=decision_id,
            expected_revision=command.get('expected_revision'),
            reason_event_id=command.get('reason_event_id'),
            reason_text=command.get('reason_text'))
        # WO-019: echo the reason event id — Desktop retires exactly that outbox entry with it.
        ack = {'type': 'driver_plan_command_ack', 'command_id': command_id,
               'intent': 'reason', 'race_instance_id': command.get('race_instance_id'),
               'session_num': command.get('session_num'), 'decision_id': decision_id,
               'expected_revision': command.get('expected_revision'),
               'reason_event_id': command.get('reason_event_id'),
               'result_revision': None, 'outcome': outcome,
               'lifecycle_phase': None, 'reason': outcome}
        return state, ledger, ack, False

    normalized, delivery, content = driver_plan_command_mod.classify_delivery(ledger, command)
    base = command if isinstance(command, dict) else {}
    if normalized is None:
        ack = {'type': 'driver_plan_command_ack', 'command_id': base.get('command_id'),
               'intent': base.get('intent'), 'race_instance_id': base.get('race_instance_id'),
               'session_num': base.get('session_num'),
               'decision_id': base.get('expected_decision_id'),
               'expected_revision': base.get('expected_revision'),
               'result_revision': None, 'outcome': 'rejected',
               'lifecycle_phase': None, 'reason': delivery}
        return state, ledger, ack, False
    if delivery == 'collision':
        ack = {'type': 'driver_plan_command_ack', 'command_id': normalized['command_id'],
               'intent': normalized['intent'], 'race_instance_id': normalized['race_instance_id'],
               'session_num': normalized['session_num'],
               'decision_id': normalized['expected_decision_id'],
               'expected_revision': normalized['expected_revision'],
               'result_revision': None, 'outcome': 'collision',
               'lifecycle_phase': None, 'reason': 'command_id_collision'}
        return state, ledger, ack, False
    if delivery == 'retry':
        ack = driver_plan_command_mod.prior_ack(ledger, normalized['command_id'])
        if ack is None:
            ack = {'type': 'driver_plan_command_ack', 'command_id': normalized['command_id'],
                   'intent': normalized['intent'], 'outcome': 'rejected',
                   'reason': 'retry_without_ack'}
        elif ack.get('outcome') in ('applied', 'retry_no_op'):
            ack['outcome'] = 'retry_no_op'
            ack['reason'] = 'same_content'
        return state, ledger, ack, False

    source = (race_facts_snapshot or {}).get('source_frame') or {}
    current_source_frame = source.get('sequence')
    reject_reason = None
    if (normalized['race_instance_id'] != race_id
            or normalized['session_num'] != session_num):
        reject_reason = 'scope_mismatch'
    elif (not isinstance(current_source_frame, int)
          or normalized['source_frame_sequence'] > current_source_frame):
        reject_reason = 'stale_source_frame'
    elif normalized['intent'] == 'amend':
        target = normalized['requested_target_lap']
        if not isinstance(current_lap, int) or target <= current_lap:
            reject_reason = 'invalid_requested_target_lap'
        elif isinstance(laps_total, int) and 0 < laps_total < 3000 and target > laps_total:
            reject_reason = 'requested_target_lap_out_of_race'
        else:
            if authority_inputs is None:
                reject_reason = 'amend_constraint_not_supported'
            elif execution_gate:
                reject_reason = 'execution_held:' + execution_gate
            elif normalized['driver_pit_sequence'] != (race_facts_snapshot or {}).get('driver_pit_sequence'):
                reject_reason = 'stale_driver_pit_sequence'
            else:
                _amend_calculation = fixed_target_authority_mod.evaluate(authority_inputs, target)
                if not _amend_calculation.get('available'):
                    reject_reason = _amend_calculation.get('reason')


    if reject_reason is None and state is None:
        reject_reason = 'no_active_plan'
    if reject_reason is not None:
        ack = {'type': 'driver_plan_command_ack', 'command_id': normalized['command_id'],
               'intent': normalized['intent'], 'race_instance_id': normalized['race_instance_id'],
               'session_num': normalized['session_num'],
               'decision_id': normalized['expected_decision_id'],
               'expected_revision': normalized['expected_revision'],
               'result_revision': None, 'outcome': (
                   'scope_mismatch' if reject_reason == 'scope_mismatch' else 'rejected'),
               'lifecycle_phase': None, 'reason': reject_reason}
    else:
        intent = plan_lifecycle_mod.DriverPlanIntent(
            command_id=normalized['command_id'], operation=normalized['intent'],
            race_instance_id=normalized['race_instance_id'],
            session_num=normalized['session_num'],
            target_decision_id=normalized['expected_decision_id'],
            expected_revision=normalized['expected_revision'],
            expected_activation_source_frame_sequence=(
                normalized['expected_activation_source_frame_sequence']),
            received_source_frame_sequence=normalized['source_frame_sequence'],
            driver_pit_sequence=normalized['driver_pit_sequence'],
            utterance_id=normalized['utterance_id'],
            requested_target_lap=normalized['requested_target_lap'],
            reason_text=normalized['reason_text'])
        if normalized['intent'] == 'amend':
            state, outcome = plan_lifecycle_mod.amend_active_plan(
                state, intent, calculation=_amend_calculation, authority_inputs=authority_inputs,
                decision_generation=canonical_mod.PROCESS_EPOCH if canonical_required else None)
        else:
            state, outcome = plan_lifecycle_mod.apply_driver_plan_intent(state, intent)
        resulting = state.plan_records.get(normalized['expected_decision_id'])
        mapped = outcome.status
        if outcome.reason in ('stale_decision', 'stale_revision',
                              'stale_activation_source_frame',
                              'stale_driver_pit_sequence', 'stale_source_frame'):
            mapped = 'stale'
        elif outcome.reason == 'scope_mismatch':
            mapped = 'scope_mismatch'
        elif outcome.reason == 'no_active_plan':
            mapped = 'no_active_plan'
        elif outcome.status != 'applied':
            mapped = 'rejected'
        ack = {'type': 'driver_plan_command_ack', 'command_id': normalized['command_id'],
               'intent': normalized['intent'], 'race_instance_id': normalized['race_instance_id'],
               'session_num': normalized['session_num'],
               'decision_id': normalized['expected_decision_id'],
               'expected_revision': normalized['expected_revision'],
               'result_revision': resulting.revision if resulting is not None and mapped == 'applied' else None,
               'outcome': mapped,
               'lifecycle_phase': resulting.phase if resulting is not None and mapped == 'applied' else None,
               'reason': outcome.reason}
    if normalized['intent'] == 'amend' and ack.get('outcome') == 'applied':
        successor = plan_lifecycle_mod.active_plan_view(state)
        authority_snapshot = dict(authority_inputs)
        authority_snapshot.update(successor_decision_id=successor.decision_id,
            successor_revision=successor.revision,
            successor_activation_frame=successor.activated_source_frame_sequence,
            target_lap=successor.target_lap,add_fuel_l=successor.add_fuel_l,set_fuel_l=successor.set_fuel_l,
            constraint_id=outcome.detail['constraint_id'])
        ack.update(successor_decision_id=successor.decision_id,successor_revision=successor.revision,
            successor_activation_frame=successor.activated_source_frame_sequence,
            successor_target_lap=successor.target_lap,successor_add_fuel_l=successor.add_fuel_l,
            successor_set_fuel_l=successor.set_fuel_l,constraint_id=outcome.detail['constraint_id'],
            authority_snapshot=authority_snapshot)
    # An old-race command must not reserve its command_id inside the new
    # race's ledger.  It still receives a scope_mismatch ACK so Desktop can
    # retire the old outbox entry.
    ack.update({k:command.get(k) for k in ('bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence') if k in command})
    if ack.get('outcome') != 'scope_mismatch':
        ledger = driver_plan_command_mod.record_ack(ledger, normalized, content, ack)
    return state, ledger, ack, ack.get('outcome') == 'applied' and normalized['intent'] != 'amend'


_pending_fuel_references = []

# 316 ピット実測の訂正と、相手1台との前後の実結果（Desktopから。pollが消費して保存する）。
_pending_pit_memory = []


def _queue_pit_memory(msg):
    if msg.get('cmd') in ('pit_sample_invalidate', 'pit_compare_outcome'):
        _pending_pit_memory.append(dict(msg))
        del _pending_pit_memory[:-20]
        return True
    return False


def _apply_pit_memory(calibrator, track, car_model, caution_state, *, cust_id=None):
    global _pending_pit_memory
    queued, _pending_pit_memory = _pending_pit_memory, []
    events = []
    for msg in queued:
        # 別コース・別車の訂正や結果は適用しない（送信時の条件と今の条件が一致する時だけ）。
        if msg.get('track') != track or msg.get('car_model') != car_model:
            log('PIT MEMORY rejected cmd=%s reason=condition_mismatch' % msg.get('cmd'))
            continue
        if msg.get('cmd') == 'pit_sample_invalidate':
            done = calibrator.invalidate_sample(track, car_model, msg.get('reason'), msg.get('sample_id'))
            log('PIT MEMORY invalidate sample=%s' % (done and done['sample_id']))
            events.append({'type': 'pit_sample_invalidated', 'ok': done is not None,
                           'already': bool(done and done.get('already')),
                           'sample_id': done and done['sample_id']})
        else:
            saved = calibrator.record_compare_outcome(track, car_model, caution_state, msg.get('outcome'), cust_id=cust_id)
            log('PIT MEMORY outcome saved=%s %s' % (saved is not None, json.dumps(msg.get('outcome'), ensure_ascii=False)))
    return events


def _pit_tyre_service(flags_seen):
    """停止中に見えた PitSvFlags の和 -> none / changed / unknown。下位4bitがタイヤ交換。"""
    if flags_seen is None:
        return 'unknown'
    return 'changed' if flags_seen & 0x0F else 'none'


def _queue_fuel_reference(value):
    if isinstance(value,dict) and len(_pending_fuel_references)<100:
        _pending_fuel_references.append(copy.deepcopy(value))

def _consume_fuel_references():
    result=list(_pending_fuel_references);_pending_fuel_references.clear();return result

def register_fuel_reference_candidate(state,calculation,current,replace_id=None):
    """Only the canonical Lifecycle owner registers a reference proposal."""
    if state is None or not calculation.get('available'):return state,None
    decision_id=calculation['decision_id']
    existing=state.plan_records.get(decision_id)
    if existing is not None:return state,existing if existing.phase in ('active','awaiting_driver') else None
    if replace_id:
        prior=state.plan_records.get(replace_id)
        if prior is None or fuel_reference_mod.reference_of(prior) is None:return state,None
        state,_=plan_lifecycle_mod.cancel_plan(state,decision_id=replace_id,reason='driver_reference_revision')
    ref=canonical_mod.clean(calculation['reference'])
    options={'available':True,'selected_plan':'A','snapshot_id':ref['source_snapshot_id'],
             'plan_a':{**calculation,'available':True},'plan_b':{'available':False},'plan_c':{'available':False}}
    state,outcome=plan_lifecycle_mod.register_plan(state,decision_id=decision_id,
        race_instance_id=current['race_instance_id'],session_num=current['session_num'],selected_plan='A',phase='awaiting_driver',
        current_driver_pit_sequence=current['driver_pit_sequence'],created_source_frame_sequence=current['source_frame_sequence'],
        target_lap=calculation['target_lap'],add_fuel_l=calculation['add_fuel_l'],set_fuel_l=calculation['set_fuel_l'],
        plan_basis={'reason':fuel_reference_mod.CONTRACT,fuel_reference_mod.CONTRACT:ref},
        validity_contract={'contract':fuel_reference_mod.CONTRACT,'consent_window_seconds':30},
        evidence_snapshot_id=ref['source_snapshot_id'],options_snapshot=options)
    return state,state.plan_records.get(decision_id) if outcome.status=='registered' else None


def _queue_strategy_decision_response(decision_id, accepted, session_num=None,
                                      dispatch_id=None):
    """WebSocket cmd 'strategy_decision_response' 受信時に呼ぶ。

    ★2026-09-17 Codex MD#6差戻し（P1）：`session_num`も運ぶ——
    `resolve_strategy_proposal()`がセッション境界を跨いだ遅延応答を拒否できるように。
    """
    global _pending_strategy_decision_responses
    if isinstance(decision_id, str) and decision_id:
        _pending_strategy_decision_responses.append(
            {'decision_id': decision_id, 'accepted': accepted is True,
             'session_num': session_num, 'dispatch_id': dispatch_id})


def _consume_strategy_decision_responses():
    global _pending_strategy_decision_responses
    v = _pending_strategy_decision_responses
    _pending_strategy_decision_responses = []
    return v


_pending_strategy_delivery_reports = []

# R-B314-4: 適用中の必須給油回数（Owner設定／Driver訂正）はDesktopが持つ。race/session付きで受け取り、
#   同じレースの判定にだけ使う。
_driver_refuel_requirement = None


def _set_driver_refuel_requirement(msg):
    global _driver_refuel_requirement
    required = msg.get('refuels_required')
    if required is not None and (not isinstance(required, int) or isinstance(required, bool)
                                 or not 0 <= required <= 9):
        return False
    _driver_refuel_requirement = {'race_instance_id': msg.get('race_instance_id'),
                                  'session_num': msg.get('session_num'),
                                  'refuels_required': required}
    return True


def count_refuels(pit_events_store):
    """Pit visits that really added fuel (0.5 L or more)."""
    added = (getattr(getattr(event, 'service', None), 'fuel_added_l', None)
             for event in (pit_events_store or {}).values())
    return sum(1 for litres in added if isinstance(litres, (int, float)) and litres >= 0.5)


def repeat_stop_crossings(*, is_time_race, lap_crossings, fuel_strategy,
                          timed_evaluation, current_lap):
    """(central, upper) own S/F crossings still to be made from THIS frame, including this lap.

    The single reading every fuel consumer shares (contract: final_lap.py). Lap-count races:
    `lap_crossings` from final_lap.lap_race_crossings_now. Timed races: the counts evaluated at
    the last completed lap, less the laps started since then (the lap counter moves before the
    new lap time arrives). Unknown or used-up counts -> None.
    """
    if not is_time_race:
        return tuple(lap_crossings)
    live = fuel_strategy if isinstance(fuel_strategy, dict) else {}
    timed = timed_evaluation if isinstance(timed_evaluation, dict) else {}
    predicted, evaluated = live.get('estimated_crossings_to_finish'), live.get('evaluated_lap')
    upper = timed.get('crossings_upper')
    # 中心と上側は評価した周がずれることがあるので、それぞれ自分の評価周から数え直す。
    upper_evaluated = timed.get('evaluated_lap', evaluated)
    if not isinstance(predicted, int):
        # 315（Monza 12/3）：暫定値は「タイムアップまでの周回＋起こり得る1周」＝上側の数。停止の要否は中心予測で決めるので、
        # 足した1周を外した数を中心、暫定値を上側にする。中心で停止を決めると、足りている車へ停止を指示した。
        upper, upper_evaluated = live.get('provisional_laps_to_time_expiry'), evaluated
        predicted = upper - 1 if isinstance(upper, int) and upper >= 2 else upper

    def now(count, at):
        passed = (max(0, int(current_lap) - at)
                  if isinstance(current_lap, (int, float)) and isinstance(at, int) else 0)
        return count - passed if isinstance(count, int) and count - passed >= 1 else None

    central, upper = now(predicted, evaluated), now(upper, upper_evaluated)
    if central is not None:
        upper = max(central, upper) if upper is not None else central
    return central, upper


def finish_authority_geometry(total_laps, current_lap, crossings, crossings_upper, avg_fuel_per_lap_l):
    """(total_laps, reserve_l) for the BOX authority, whose distance is total - lap + 1.

    A car that will complete fewer laps than the race total (lapped) gets its own finishing
    lap number; the upper forecast is carried as reserve (see stop_reserve_l).
    """
    reserve = fuel_strategy_mod.stop_reserve_l(
        avg_fuel_per_lap_l, crossings, crossings_upper, endurance_fuel_mod.DEFAULT_RESERVE_L)
    if (isinstance(total_laps, int) and isinstance(current_lap, int) and isinstance(crossings, int)
            and 1 <= current_lap <= total_laps and 1 <= crossings < total_laps - current_lap + 1):
        total_laps = current_lap + crossings - 1
    return total_laps, reserve


def hold_repeat_fuel_stop(*, pit_events_store, requirement, race_instance_id, session_num,
                          fuel_level_l, avg_fuel_per_lap_l, crossings, crossings_upper,
                          lap_dist_pct, multi_stop):
    """R-B314-4: after a refuel, no automatic further stop Plan while saving reaches the flag.

    True: hold. False: the rule does not apply (before any refuel, a multi-stop endurance
    plan, an unmet required refuel count). 'short': saving cannot cover the shortage on the
    upper crossing count (the caller confirms it). None: fuel values unknown.
    """
    refuels = count_refuels(pit_events_store)
    if refuels < 1 or multi_stop is True:
        return False
    if (isinstance(requirement, dict)
            and requirement.get('race_instance_id') == race_instance_id
            and requirement.get('session_num') == session_num
            and isinstance(requirement.get('refuels_required'), int)
            and refuels < requirement['refuels_required']):
        return False
    reachable = fuel_strategy_mod.repeat_stop_not_required(
        fuel_level_l, avg_fuel_per_lap_l, crossings, crossings_upper, lap_dist_pct)
    return 'short' if reachable is False else reachable


# **保留中**の再停止は、'short' がこの秒数（session time）続いて初めて解除する。S/F直後に周内位置だけ先に戻り、
# 残り通過回数が古い数フレームで、1周分の不足に見えるのを弾く（暫定値）。保留していない時は遅らせない。
REPEAT_STOP_CONFIRM_S = 2.0


def step_repeat_stop_gate(gate, verdict, session_time_s):
    """Advance the repeat-stop gate by one frame. gate = (held, short_since).

    Returns (gate, block, event); event is 'held' / 'released' / None. 'released' means a
    held Plan must be rebuilt from current measurements before anything is committed.
    """
    held, short_since = gate
    if verdict == 'short' and held:
        if not isinstance(session_time_s, (int, float)):
            return (held, short_since), True, None
        if short_since is None or session_time_s < short_since:
            short_since = session_time_s
        if session_time_s - short_since < REPEAT_STOP_CONFIRM_S:
            return (held, short_since), True, None
        return (False, None), True, 'released'
    if verdict == 'short':
        return (False, None), False, None
    if verdict is True:
        return (True, None), True, (None if held else 'held')
    if verdict is None:
        return (held, None), held, None
    return (False, None), held, ('released' if held else None)


def _queue_strategy_delivery_report(decision_id, outcome, session_num=None,
                                    dispatch_id=None, utterance_id=None, text_hash=None):
    """WebSocket cmd 'strategy_decision_delivery' 受信時に呼ぶ。

    ★2026-09-17 Codex MD#8差戻し（P1）：Desktopが実際に発話できたか
    （audible）／届かなかったか（dropped_before_audible・audible_interrupted・
    suppressed_by_user）をBridgeへ返す経路。`apply_proposal_delivery()`が
    これを適用する。

    ★WO015反例修復：utterance_id/text_hashはDesktop側が実際にspeak()へ
    渡した凍結本文の識別子（出力からsourceへ逆追跡するためのもの）。apply_
    proposal_delivery()の受理判定には使わず、そのままack（下のpublish）へ
    転記するだけ——scalarなoutcome一致だけでは「同じ本文のACKか」を
    Desktop側が確認できなかった（独立反証「scalarACK completionが
    sameIDreceiptでない」）。
    """
    global _pending_strategy_delivery_reports
    if isinstance(decision_id, str) and decision_id:
        _pending_strategy_delivery_reports.append(
            {'decision_id': decision_id, 'outcome': outcome, 'session_num': session_num,
             'dispatch_id': dispatch_id, 'utterance_id': utterance_id, 'text_hash': text_hash})


def _consume_strategy_delivery_reports():
    global _pending_strategy_delivery_reports
    v = _pending_strategy_delivery_reports
    _pending_strategy_delivery_reports = []
    return v


# ★2026-07-26 Unit E0 v2 (Codex P0-4)：allow-list ゲート（deny-by-default）。
#   activity!=ACTIVE 中に通す type だけを明示列挙。radio / judge_call / pace_check
#   等の音声関連は全部 deny。PTT/接続/デバイス等の非音声メタと session_summary
#   （呼び出し側 should_fire_race_summary で判定）だけ通す。
ACTIVITY_ALLOWED_META_TYPES = frozenset({
    # 物理ハードウェア・システム
    'mic_error', 'mic_level',
    # ptt_text は本人が明示的に押した手動会話。非搭乗中も会話結果だけは届けるが、
    # activity を ACTIVE へ戻す根拠にはしない。自動無線の停止契約は維持する。
    'ptt', 'ptt_text', 'ptt_audio', 'ptt_error', 'ptt_diagnostic',
    'ptt_set', 'ptt_mismatch', 'ptt_config',
    'vol_set',
    # 接続状態
    'iracing_connected', 'iracing_disconnected', 'telemetry_error',
    'session_info',
    # データのみ（音声化されない・renderer 内部で消費）
    'driver_state', 'driver_activity', 'speak_gate', 'lap_sectors', 'pit_timing',
    # ★2026-09-17 Codex MD#8差戻し（P1）：Driver応答の受領ack。Desktopはackが
    #   返るまでoutboxに保持して再送するため、非搭乗ゲートで落とすと永久に
    #   再送し続ける。音声イベントではない。
    'strategy_decision_ack', 'strategy_delivery_ack', 'driver_plan_command_ack', 'fuel_reference_ack',
    'box_authority_snapshot', 'box_delivery_ack', 'canonical_lifecycle_snapshot',
    # ACTIVE -> DRIVER_HANDOFF の遷移後に生成される耐久引き継ぎパケット。
    # 通常 radio にすると非搭乗ゲートで破棄されるため、データイベントとして届け、
    # renderer が一度だけ本人向け無線へ変換する。
    'chief_engineer_handoff',
    # UI の liveness 判定に必要。ガレージ/ピット中も正常 telemetry は流れているため、
    # activity gate で落とすと desktop が「停止」と誤認する。音声イベントではない。
    'telemetry_live',
    'pit_loss_calibration',
    'pit_sample_invalidated',
    # U1：全車snapshot（データのみ・音声化されない）。非搭乗中も記録・受信を止めない。
    'field_snapshot',
    # session_summary は呼び出し側で should_fire_race_summary() ガード。
    # broadcast() は素通しし、broadcast() の戻り値で送信成功を確認する契約。
    'session_summary',
})


def _activity_allows_broadcast(event):
    """★2026-07-26 Unit E0 v2 (Codex P0-4)：allow-list ゲート。

    ACTIVE は全許可。それ以外は ACTIVITY_ALLOWED_META_TYPES に含まれる type のみ通す。
    radio/judge_call/pace_check 等の本人向け自動音声は deny-by-default で停止。
    """
    if driver_activity_mod.should_auto_fire(_driver_activity):
        return True
    etype = event.get('type')
    return etype in ACTIVITY_ALLOWED_META_TYPES

def set_quiet_mode(seconds=600):
    """ドライバーが『あんまり喋らなくていい』と言った時に呼ぶ。
       ★P3〜P5の予算を絞るだけで、P0/P1(安全)には一切効かない。
       2026-07-20のデブリーフでモデルが「言わなくていいと言われたから速いクラスを報告しなかった」
       と述べた事故の再発防止＝"静かに"の意味を構造で限定する。"""
    _director['quiet_until'] = time.time() + seconds
    log("DIRECTOR: quiet mode ON for %ds (P3-P5 budget x%.1f / safety unaffected)" % (seconds, QUIET_FACTOR))

def _director_allows(kind, prio, now):
    """発話してよいかを1箇所で決める。落とした時は必ず理由をログに残す（測れないものは直せない）。"""
    if prio <= 2:
        return True, None                       # 安全と手順は無条件で通す
    for p in range(0, prio):                    # 上位が直近に喋っていたらダック
        last = _director['last_by_prio'].get(p, 0)
        if now - last < DUCK_WINDOW.get(prio, 8.0):
            return False, 'ducked_by_P%d' % p
    quiet = now < _director['quiet_until']
    cap = BUDGET_MAX.get(prio, 2)
    if quiet:
        cap = max(1, int(cap * QUIET_FACTOR))
    _director['recent'] = [r for r in _director['recent'] if now - r[0] < BUDGET_WINDOW]
    used = sum(1 for r in _director['recent'] if r[1] == prio)
    if used >= cap:
        return False, 'budget_P%d_%d/%d%s' % (prio, used, cap, '_quiet' if quiet else '')
    return True, None

def director_commit(prio, kind='radio'):
    """rendererが実際に再生を開始した時に呼ぶ＝ここで初めて予算とダッキング基準を消費する。
       （通過時計上だと、黙った判断コールが下位を不当に抑制してしまう）"""
    try:
        now = time.time()
        _director['last_by_prio'][prio] = now
        if not (kind == 'multiclass' and prio == 4):       # 316：6秒コールは他の情報コールの予算を使わない
            _director['recent'].append((now, prio))
        log("DIRECTOR spoke: %s (P%d)" % (kind, prio))
    except Exception:
        pass

# ★P0（2026-07-21 Codexレビュー再々指摘・四度目の指摘で拡張）：SessionNum変更時に一括resetすべき
#   「セッション限定状態」をここに集約する。個別変数をmaybe_reset_on_session_num_changeへ都度書き足す
#   方式だと、新しい状態変数を追加した時に"resetし忘れ"が再発する——実際に二度起きた
#   （1回目：fuel_strategy_warned/fuel_per_lap_hist/fuel_at_lap_start/lap_time_hist/fuel_strategy。
#    2回目：pace_check_last_lap/lap_delta_hist/leader_lap_time_hist/leader_last_laptime_seen/
#    prev_session_state/race_start_time/pit_enter_time/pit_enter_pos——特にペース履歴と
#    リーダー周回履歴は、新セッションのペース判断・残り周回推定へ前セッションの値を混入させていた）。
#   新しいセッション限定状態を追加する時は、**必ずこの辞書にも足すこと**（単一の真実源）。
def _session_scoped_reset_values():
    return {
        'checker_out_notice_sent': False,
        'last_laps_remaining_est': None,
        'final_lap_notice_sent': {5: False, 3: False, 1: False},
        '_timed_final_eval': {'reason': 'awaiting_completed_lap'},
        '_milestone_laps': None,
        '_lap_finish_eval': None,
        '_last_valid_timed_finish': None,
        'fuel_strategy_warned': False,
        'fuel_per_lap_hist': [],
        'fuel_at_lap_start': None,
        'lap_time_hist': [],
        'fuel_strategy': None,
        'fuel_warning_band': None,
        'pit_this_lap': False,
        # ★2026-07-21 四度目の指摘で追加
        'pace_check_last_lap': -99,             # 初期値と同じ（3周に1回のペース判断間引きの基準）
        'lap_delta_hist': [],                   # 前セッションのペース傾向データを混入させない
        'leader_lap_time_hist': [],             # 前セッションのリーダー周回履歴を混入させない
        'leader_last_laptime_seen': None,
        'prev_session_state': 0,                # 初期値と同じ
        'race_start_time': None,
        'pit_enter_time': None,
        'pit_enter_pos': None,
        'pit_exit_lap': None,
        'pit_entry_announced_stop': False,
        # ★2026-07-21 五度目の指摘で追加
        'summary_sent': False,
        'checkered_pending': False,
        'session_racing_started': False,
        'session_laps': [],
        # Pit facts are session-scoped debrief evidence.  Keeping them in
        # this shared reset source clears both SessionNum and signature paths.
        'pit_events': [],
        # ★スライス1：セッションを跨いで持ち越すと、前回の条件を今回の事実として喋る。
        #   pit_events と同じ扱いにして、両リセット経路から同じ値を取る。
        'race_start_class_pos': None,
        # ★スライス2（2026-08-25）Decision ID の結合キー。
        #   提案 → pit exit → blend安定 → session終了 は既に別々に broadcast されて
        #   いたが、どれも同じ判断の話だと分かる鍵を持っていなかったため、採点結果が
        #   毎回捨てられていた。ここに置いて両リセット経路から同じ値を取る。
        'active_decision_id': None,
        'active_decision_plan': None,
        # ★2026-09-16 Codex MD#4差戻し：Driver応答待ちの提案も同じリセット経路で捨てる
        #   （前セッションの未合意提案を次セッションへ持ち越さない）。
        'pending_strategy_proposal': None,
        'strategy_options_proposal_sent': False,
        # ★2026-09-17 Codex MD#8差戻し（P1）：配送状態（None／'inflight'／'audible'／
        #   'audible_completed'<WO015>）もセッション境界で捨てる。前セッションの
        #   「提示済み」を持ち越さない。
        'strategy_proposal_delivery_state': None,
        # ★2026-09-17 MD#9チェック差戻し（P1-1）：配送試行の連番。decision_idは
        #   再提案で同一になるため、試行の区別にはこれが要る。
        'strategy_proposal_dispatch_seq': 0,
        # ★2026-09-17 MD#9再々差戻し（Codex実測②）：SubSessionID／SessionIDが
        #   両方取れない環境向けのdecision_idフォールバック。**この関数が呼ばれる
        #   たび**（＝SessionNum変更・signature変更のどちらのリセット経路でも）新しく
        #   発行する——同じbridgeプロセスを起動したまま別レースへ移っても、
        #   セッション境界を跨げば必ず別のfallback値になる。
        'race_instance_fallback_id': uuid.uuid4().hex[:12],
        'declined_plan_signatures': [],
        'gap_authority_records': {},
        'session_setup_fingerprint': '',
        'session_series_id': None,
        'last_weather': None,
        # ★2026-07-23 Codex再指摘 P1：予選で予算満杯のままレース開始→最初の警告が通らない
        #   事故を防ぐ。SessionNum変更時に候補予算をリセット（judge_llm_call_timesは他の
        #   セッション限定状態と同じくセッション毎に独立させる）。
        'judge_llm_call_times': [],
        # skipログの間引き用（kind -> 最後にskipログを出した時刻）。セッションを跨いだら
        # クリアしないと、前セッションの「もう最近ログ出した」状態が残って、新セッションの
        # 最初のskipログが出ないことがある＝一貫してセッション限定状態として扱う。
        'judge_llm_skip_log_last': {},
        # ★2026-07-24 Codex P1：接触監視状態はセッションを跨がないこと。
        #   予選中に接触→レースへセッション遷移→前セッションのSessionTime基準がレースへ持ち越し
        #   → 5秒後判定ロジックが破綻し誤発話 or 永久サイレント。ここに置いてsig/SessionNum両経路で強制リセット。
        'post_contact_watch_start': None,
        'post_contact_speed_ok': True,
        # ★2026-07-26 Unit E0（Codex指示）：Driver Handoff 状態もセッションを跨がない。
        #   前セッションで garage 帰還した状態が新セッションへ持ち越されると、レース開始時に
        #   INACTIVE_DRIVER 誤判定で自動発話が全停止する事故になる。新セッションは ACTIVE から始める。
        '_driver_activity_local': driver_activity_mod.ACTIVE,
        '_driver_activity_handoff_start': None,
        # ★v3 Codex P0-4：pending summary もセッションを跨がない。
        #   前セッションで送信失敗した summary を新セッションで送ると誤情報になる。
        '_pending_summary': None,
        '_pending_non_race_summary': None,
        '_pending_checker_notice': None,
        # ★Build 265 Codex 差戻し 3：クリーン周判定はセッションを跨がない。
        '_lap_start_incidents': None,
        '_lap_had_pit_road': False,
        '_lap_had_pit_road_prev': False,
        '_lap_had_off_track': False,
        '_clean_lap_candidate_count': 0,
        # ★Build 266 Phase E：Session Race Stateもセッションを跨がない。
        '_session_race_state': session_race_state_mod.init_state(),
        '_pit_repair_opt_observed_max': None,
        '_pit_damage_s_max': None,
        '_pit_service_tracker': session_race_state_mod.init_pit_service_tracker(),
        '_pending_recalculations': [],
        '_pending_recalc_baselines': {'fuel': None, 'pace': None},
        '_onpit_dwell_s': 0.0,
        '_limiter_cycle_armed': False,
        'clean_fuel_per_lap_hist': [],
        'clean_lap_time_hist': [],
        '_fuel_dev_episode': 0,
        '_pace_dev_episode': 0,
        # Handoff must never carry a tyre measurement across a new session.
        'last_tire_report': None,
        # ★P0-1（2026-09-10 Codex差戻し）：checker_fuel_freeze を個別リセット箇所
        #   （sig変更・SessionNum変更）に直書きしていたら、この辞書のコメントが警告する
        #   「resetし忘れ」パターンを自ら再現していた。単一の真実源へ統合する。
        'checker_fuel_freeze': None,
    }


def apply_recommended_plan_fuel(plan_owners, plan_id, recommended_add, recommended_set):
    """Persist an authority-approved top-up in every live copy of one plan.

    Returns True only if a selected-plan dictionary was actually changed.
    The poll loop uses this pure helper so tests exercise the write path rather
    than merely searching for an assignment string in this source file.
    """
    if (not isinstance(plan_id, str) or not isinstance(recommended_set, int)
            or not isinstance(recommended_add, (int, float))):
        return False
    changed = False
    for owner in plan_owners:
        if not isinstance(owner, dict):
            continue
        plan = owner.get('plan_' + plan_id.lower())
        if isinstance(plan, dict):
            plan['add_fuel_l'] = round(float(recommended_add), 3)
            plan['set_fuel_l'] = int(recommended_set)
            changed = True
    return changed


def derive_pit_phase(lifecycle_state, on_pit_road, lap, pit_exit_lap):
    """Return the driver-facing pit phase from SDK-owned state only."""
    if lifecycle_state in (race_lifecycle.PLAYER_FINISHED, race_lifecycle.DEBRIEF):
        return 'finished'
    if bool(on_pit_road):
        return 'pit_lane'
    if (isinstance(lap, (int, float)) and isinstance(pit_exit_lap, (int, float))
            and lap <= pit_exit_lap):
        return 'out_lap'
    return 'racing'


def build_telemetry_identity_field(info):
    """★P0-3（2026-09-10 Codex差戻し対応）：telemetry_live payload の 'cust_id'
    フィールドを生成する共用純粋関数。poll_iracing() の telemetry_live broadcast
    から呼ばれる本番コード（切り出しただけ・ロジックは同一）。単体テストから
    直接呼べる——文字列grepでの間接確認ではなく、実際にこの関数を呼んで
    telemetry_live へ渡る値そのものを検証できる。

    Args:
      info: parse_session_info() の戻り値（player_cust_id を含む dict）

    Returns:
      telemetry_live payload の 'cust_id' に入れる値（int または None）
    """
    return info.get('player_cust_id') if isinstance(info, dict) else None


def build_summary_identity_and_freeze_fields(info, checker_fuel_freeze):
    """★P0-1/P0-3（2026-09-10 Codex差戻し対応）：session_summary payload の
    'cust_id' / 'fuel_at_finish' / 'checker_fuel_l' フィールドを生成する
    共用純粋関数。poll_iracing() の session_summary 構築2箇所（sig変更時の
    途中summary・通常のsummary）から呼ばれる本番コード。単体テストから直接呼べる。

    Args:
      info: parse_session_info() の戻り値（player_cust_id を含む dict）
      checker_fuel_freeze: evaluate_checker_fuel_freeze() が返した freeze 値

    Returns:
      {'cust_id': ..., 'fuel_at_finish': ..., 'checker_fuel_l': ...} の dict。
      非有限値(NaN/inf)や非数値は fuel フィールドで None に落とす（捏造しない）。
    """
    cust_id = info.get('player_cust_id') if isinstance(info, dict) else None
    fuel_ok = (checker_fuel_freeze is not None
               and isinstance(checker_fuel_freeze, (int, float))
               and math.isfinite(checker_fuel_freeze))
    fuel_value = checker_fuel_freeze if fuel_ok else None
    return {
        'cust_id': cust_id,
        'fuel_at_finish': fuel_value,
        'checker_fuel_l': fuel_value,
    }


def maybe_reset_on_session_num_change(cur_snum, last_session_num, race_lifecycle_fsm):
    """★P0（2026-07-21 Codexレビュー・再々指摘で拡張）：SessionNumが変わっていたら
    race_lifecycle_fsmと、セッションをまたいではいけない全状態（_session_scoped_reset_values参照）を
    一括resetする。保留中(gate待ち)のradioイベントも前セッションの内容を持ち越さないよう捨てる。
    poll_iracing()から毎フレーム呼ばれる本番コード。単体テストからも直接呼べる。

    Returns: (changed: bool, reset_values: dict|None)
             changed=Trueの時、呼び出し側はreset_valuesの各キーで対応するローカル変数を上書きする
             こと。changed=Falseの時はNone（既存値をそのまま使う）。
    """
    if cur_snum is not None and last_session_num is not None and cur_snum != last_session_num:
        log("SESSION NUM CHANGED: %s -> %s — session-scoped state reset" % (last_session_num, cur_snum))
        race_lifecycle_fsm.reset()
        # ★保留中(gate待ち＝コーナー/ブレーキ中で発話を待たされているradio)も前セッションの内容。
        #   次のセッションへ持ち越すと、無関係になったタイミングで古い無線が飛ぶ事故になる。
        _gate_state['pending'] = None
        _gate_state['since'] = 0.0
        return True, _session_scoped_reset_values()
    return False, None


def evaluate_checker_fuel_freeze(previous_lifecycle_state, lifecycle_state,
                                  checker_fuel_freeze, current_fuel):
    """★P0-1（2026-09-10 Codex差戻し対応）：プレイヤー完走時点のfuelを一度だけfreezeする
    判定を純粋関数化。poll_iracing()から毎フレーム呼ばれる本番コード（切り出しただけ・
    ロジックは同一）。単体テストから直接呼べる。

    Args:
      previous_lifecycle_state: 前フレームのrace_lifecycle_fsm.state
      lifecycle_state:          今フレームのrace_lifecycle_fsm.state（update後）
      checker_fuel_freeze:      現在のfreeze値（Noneならまだfreeze前 or reset済み）
      current_fuel:             今フレームのtelemetry fuel値

    Returns:
      新しいcheckerFuelFreeze値。PLAYER_FINISHEDへの遷移エッジで、まだfreezeされて
      いなければcurrent_fuelをfreeze。それ以外は入力のcheckerFuelFreezeをそのまま返す
      （既にfreeze済みなら上書きしない・遷移エッジでなければ変化なし）。
    """
    if (previous_lifecycle_state != 'PLAYER_FINISHED'
            and lifecycle_state == 'PLAYER_FINISHED'
            and checker_fuel_freeze is None):
        return current_fuel
    return checker_fuel_freeze


def evaluate_post_contact_watch(watch_start, speed_ok, now_time, current_speed,
                                watch_duration_sec=5.0, min_speed_mps=8.33):
    """★2026-07-24 Codex P0：post_contact_ok の5秒観察窓判定を純粋関数化。
    poll_iracing()から毎フレーム呼ばれる本番コード（切り出しただけ・ロジックは同一）。
    単体テストから直接呼べる。

    Args:
      watch_start:      監視開始時刻(SessionTime基準)。Noneで未監視
      speed_ok:         監視中にSpeed>min_speed_mpsを維持できているかフラグ
      now_time:         現在時刻(SessionTime)。Noneでデータ欠損
      current_speed:    現在の車速(m/s)。Noneでデータ欠損
      watch_duration_sec: 監視窓の長さ（デフォルト5秒＝Yuji仕様）
      min_speed_mps:    走行継続と判定する下限車速（デフォルト8.33m/s=30km/h）

    Returns:
      (should_broadcast: bool, new_watch_start: float|None, new_speed_ok: bool)
      - should_broadcast=True：呼び出し側は post_contact_ok radio を出す
      - new_watch_start=None：監視終了（判定確定・欠損・リセット）
      - new_speed_ok=True：次の crash_check 用にrearmされた状態
    """
    if watch_start is None:
        return False, None, True                              # 未監視ならそのまま
    if now_time is None or current_speed is None:
        return False, None, True                              # データ欠損は監視破棄
    if current_speed < min_speed_mps:
        speed_ok = False                                      # 途中で失速＝Pattern A(停止)判定
    elapsed = now_time - watch_start
    if elapsed >= watch_duration_sec:
        return speed_ok, None, True                           # 判定終了：Pattern Bだけ発話
    return False, watch_start, speed_ok                       # 監視継続


SPEECH_EVENT_TYPES = ('radio', 'judge_call', 'pace_check')
# ★P0（2026-07-21 Codexレビュー再々指摘）：発話につながる全イベント種別をここに列挙する。
#   旧実装は('radio','judge_call')のみで、'pace_check'（rendererのcheckPaceJudgmentがspeak()を
#   直接呼ぶ）がdirector_gate自体を素通りしていた＝DEBRIEF中でもpace判断の無線が発話されうる穴。
#   'driver_state'/'iracing_connected'/'session_info'/'lap_sectors'/'pit_timing'/mic系/ptt系/vol系は
#   データ通知またはUI操作で発話に繋がらないため対象外（renderer.htmlのws onmessage分岐で確認済み）。
#   'iracing_disconnected'/'ptt_mismatch'はbridgeVoice()経由で発話するが、レース内容ではなく
#   システム状態の通知のため、DEBRIEF中でも案内できる方が安全側と判断し対象外のまま。


def director_gate(event):
    """broadcast() の入口で全イベントを裁く。True=通す / False=捨てる。"""
    try:
        et = event.get('type')
        if et not in SPEECH_EVENT_TYPES:
            return True                          # テレメトリ等の非発話イベントは対象外
        kind = event.get('trigger') or event.get('kind') or ''
        # ★P0（2026-07-21 Codexレビュー再指摘）：DEBRIEFでは走行中ディレクターを停止する。
        #   許可リスト外のtrigger（通常のレース無線）は理由付きで捨てる。
        if not race_lifecycle.director_active(_lifecycle_state) and kind not in DEBRIEF_ALLOWED_TRIGGERS:
            log("DIRECTOR drop: %s reason=debrief_state" % kind)
            return False
        prio = 4 if _is_gap_information(event) else PRIORITY.get(kind, DEFAULT_PRIORITY)
        if (kind=='strategy_plan_proposal' and event.get('reason')==fuel_reference_mod.CONTRACT
                and event.get('selected_plan')=='A'
                and ((event.get('decision_plan') or {}).get('provisional_history') or {}).get('contract')==fuel_reference_mod.CONTRACT):
            # A reply to the driver's reference consultation is procedure,
            # rather than an unsolicited background strategy suggestion.
            prio=2
        # ★2026-07-20 Codexレビュー P0-1：bridgeで決めた優先度が renderer に伝わっておらず、
        #   crash_check以外の安全コールが全て既定のP4扱いになっていた（＝安全保証が成立していない）。
        #   イベント自体に載せて発話の最後まで運ぶ。
        event['prio'] = prio
        now = time.time()
        if kind == 'multiclass' and event.get('stage') == 1:
            # 316：6秒コールは車ごとの段階で重複を防ぐ。P4の発話予算と直前の3秒コール(P1)によるダックで落とさない。
            log("DIRECTOR pass: %s (P%d) approach_prepare" % (kind, prio))
            return True
        ok, why = _director_allows(kind, prio, now)
        if not ok:
            log("DIRECTOR drop: %s (P%d) reason=%s" % (kind, prio, why))
            return False
        # ★Codex指摘：ここで計上してはいけない。judge_callはNO_CALLで黙ることがあり、
        #   通過時に計上すると「黙ったのに予算を食い、下位をダックする」不正が起きる。
        #   計上は renderer が実際に再生を開始した時（cmd:'spoke'）に行う。
        log("DIRECTOR pass: %s (P%d)" % (kind, prio))
        return True
    except Exception as _de:
        log("DIRECTOR error (fail-open): " + str(_de))
        return True                              # 判断に失敗したら通す＝安全側

# ══ 後方から迫る同クラス集団の「形」を読む（2026-07-20 Yuji要望）══
#   台数だけでは対処が決められない。ドライバーの言葉：
#     「2台が3秒以内で接近時とか。仮に3台が10秒以内でも2+1台で来てるとか。
#       等間隔で来てる場合、"GTPが等間隔に7台くるぞ"」
#   固まって来る＝一度譲れば終わる／分かれて来る＝間に息継ぎがある／
#   等間隔の列車＝長時間付き合う覚悟が要る。対処が全く変わるので形を伝える。
MC_OBSERVE_SEC = 15.0     # 隊列を見るための観測窓
MC_PREPARE_SEC = 6.0      # 上位クラス接近：準備コール
MC_PREFETCH_SEC = 7.0   # 音声準備用。発話の閾値には使わない。
MC_IMMINENT_SEC = 2.0     # 上位クラス接近：直前コール
MC_PACK_SEC    = 3.0      # この秒数以内に続いていれば「固まっている」
MC_REARM_SEC   = 8.0      # 準備発話は6秒。再武装はここまで離れた時だけ（境界振動での連呼防止）
MC_TRAIN_TOLERANCE = 0.5  # 等間隔判定：車間のばらつきが平均のこの割合以内なら「列車」

# ★2026-07-23 Codex設計：LLM頭脳・自動発火(judge_call)のコスト間引き。
#   各判定(danger/battle/catchup/defend等)には既に車単位の重複防止(再武装・段階管理)があるが、
#   パックレースで複数の異なる車が同時多発すると、車ごとの重複防止をすり抜けてLLM問い合わせが
#   積み上がる。ここでは「発話予算」でなく「LLMへ問い合わせる回数」自体に全体の上限を設ける
#   （NO_CALLで終わってもAPI課金は発生するため、間引きはLLMを呼ぶ前が本丸）。
#   dangerは安全直結の予告なので間引き対象外＝常に通す。
JUDGE_LLM_BUDGET_MAX = 6      # 直近JUDGE_LLM_BUDGET_WINDOW秒間に、間引き対象kindで最大この回数までLLMへ問い合わせる
JUDGE_LLM_BUDGET_WINDOW = 60.0
# ★2026-07-23 Codex再指摘 P0：セッション中1回きり・間引くと永久消失する種類は対象外にする。
#   dangerは危険ドライバー予告（同一車1回のみdanger_ever_warnedで永久ロック）。
#   間引くと通知そのものが失われるため常にTrueで通す（実API課金はサーバー側api_usage_log
#   が正・こちらは"候補予算"としてattempt回数を絞るだけ）。
# ★2026-07-24 towing削除に伴い、towingをこのセットから除去。
JUDGE_LLM_NEVER_THROTTLE = {'danger'}
# ★2026-07-23 Codex再指摘（運用問題）：予算切れ中、上位ロジックは~0.1秒毎に候補を再判定するため
#   1候補あたり最大約600回のcandidate-skipログになる。kind単位で最大この秒数に1回だけログを出す
#   （初回のskip→JUDGE_LLM_SKIP_LOG_DEDUP_SEC経過→次のskipが出た時のみログ。判定・返り値は不変）。
JUDGE_LLM_SKIP_LOG_DEDUP_SEC = 10.0


def _judge_llm_gate(kind, call_times, now, skip_log_last=None):
    """judge_call broadcast直前のローカル"候補"間引き（_director_allowsと同じくnowを引数で受け取りテスト可能にする）。

    True=このままLLMへ送ってよい / False=ローカルで沈黙(LLMを一切呼ばない=課金なし)。

    ★"候補"予算：本関数はbroadcast()の直前で消費する。broadcast()内のdirector_gate()が
      その後sendを破棄した場合、実際にはLLMは呼ばれないがcall_timesには残る。
      実API原価の集計はサーバー側api_usage_log（server.jsのrecordApiUsage）を正とし、
      本ゲートは「Bridge側がLLM呼び出しをattemptする回数」の候補予算として扱う。
      broadcast()自体を素通りする既存のdirector_gateとは別の関門（LLMを呼ぶ前 vs 喋る前）。

    call_timesは呼び出し元が持つ直近呼び出し時刻のlist（破壊的に操作する＝リストそのものを
    状態として使う）。SessionNum変更・sig変更時は_session_scoped_reset_values()で[]へリセット
    される（前セッションの候補予算を持ち越してレース最初のcallが通らなくなる事故を防ぐ）。

    skip_log_lastは省略可（dict：kind -> 最後にskipログを出した時刻）。渡されていれば、
    JUDGE_LLM_SKIP_LOG_DEDUP_SEC秒に1回だけログを出す（毎ポーリング=~600回/60秒の連呼を防ぐ）。
    """
    if kind in JUDGE_LLM_NEVER_THROTTLE:
        return True
    while call_times and now - call_times[0] > JUDGE_LLM_BUDGET_WINDOW:
        call_times.pop(0)
    if len(call_times) >= JUDGE_LLM_BUDGET_MAX:
        should_log = True
        if skip_log_last is not None:
            last = skip_log_last.get(kind, 0.0)
            if now - last < JUDGE_LLM_SKIP_LOG_DEDUP_SEC:
                should_log = False
            else:
                skip_log_last[kind] = now
        if should_log:
            log("JUDGE_LLM_GATE candidate-skip kind=%s (budget %d/%ds reached, no LLM attempt)"
                % (kind, JUDGE_LLM_BUDGET_MAX, int(JUDGE_LLM_BUDGET_WINDOW)))
        return False
    call_times.append(now)
    # 成功時はskip_log_lastから該当kindをクリア（次に予算切れになった時は改めて1回ログを出す）。
    if skip_log_last is not None:
        skip_log_last.pop(kind, None)
    log("JUDGE_LLM_GATE candidate-allow kind=%s (%d/%d used this window)"
        % (kind, len(call_times), JUDGE_LLM_BUDGET_MAX))
    return True

def _describe_traffic(gaps):
    """後方車のギャップ列(昇順)から形を返す。 -> (shape, clusters)
       shape: single / pack / split / train
       clusters: 各かたまりの台数（例 [2,1] = 2台の後にもう1台）"""
    n = len(gaps)
    if n <= 1:
        return 'single', [1]
    clusters, cur = [], 1
    for i in range(1, n):
        if gaps[i] - gaps[i-1] <= MC_PACK_SEC:
            cur += 1
        else:
            clusters.append(cur); cur = 1
    clusters.append(cur)
    if n >= 4 and len(clusters) == 1:
        # 全部繋がっている＝列車。間隔が揃っていれば「等間隔」と呼べる
        steps = [gaps[i] - gaps[i-1] for i in range(1, n)]
        avg = sum(steps) / len(steps)
        # ★2026-07-20 Codexレビュー P2-8：max(1.0, avg*0.5) は平均間隔が小さい時に1秒まで許容し、
        #   仕様「ばらつきが平均の50%以内」より大幅に緩かった。ゼロ除算対策と許容幅を分離する。
        if avg >= 0.2 and max(abs(x - avg) for x in steps) <= avg * MC_TRAIN_TOLERANCE:
            return 'train', clusters
    if len(clusters) == 1:
        return ('pack' if n > 1 else 'single'), clusters
    return 'split', clusters


def evaluate_multiclass_approach(previous, current_gap, now_time,
                                 min_gap_sec=0.25,
                                 min_observation_sec=0.5,
                                 max_observation_sec=2.0,
                                 min_closure_sec=0.15):
    """Require measured closing motion before calling a faster class.

    A cross-class speed rating only says the car class is normally quicker; it
    does not prove this particular car is approaching.  A spun/stopped P217
    can sit just behind the player after being passed and used to produce
    "P217, 0 seconds behind".  Keep a short gap history and fail closed until
    the positive behind-gap has measurably shrunk.
    """
    if not isinstance(current_gap, (int, float)) or not isinstance(now_time, (int, float)):
        return False, previous, 'invalid'
    current = (float(current_gap), float(now_time))
    if current_gap <= min_gap_sec:
        return False, current, 'crossing_or_jitter'
    if not previous or len(previous) != 2:
        return False, current, 'warming'
    previous_gap, previous_time = previous
    if not isinstance(previous_gap, (int, float)) or not isinstance(previous_time, (int, float)):
        return False, current, 'invalid_previous'
    elapsed = now_time - previous_time
    if elapsed < min_observation_sec:
        return False, previous, 'warming'
    if elapsed > max_observation_sec:
        return False, current, 'stale_previous'
    closure = previous_gap - current_gap
    approaching = closure >= max(min_closure_sec, elapsed * 0.10)
    return approaching, current, ('closing' if approaching else 'not_closing')

def _multiclass_due(cls, candidates, delivered_stages):
    """未報告の接近段階を持つ車を1台返す -> (row, stage) / None。

    直前段階(2秒以内)を準備段階(6秒以内)より先に、同段階は到達が早い順。
    秒差が距離からの推定しか無い車は、数値なしの準備段階だけ（直前段階の閾値には使わない）。
    """
    due = []
    for row in candidates:
        if row['gap'] > MC_PREPARE_SEC:
            continue
        stage = 2 if (row['gap'] <= MC_IMMINENT_SEC and row.get('source') == 'sdk_est_time') else 1
        if stage > delivered_stages.get((cls, row['car_idx']), 0):
            eta = row['eta'] if isinstance(row.get('eta'), (int, float)) else 999999
            due.append(((-stage, eta, row['gap']), row, stage))
    if not due:
        return None
    _, row, stage = min(due, key=lambda item: item[0])
    return row, stage


def _log_rel_gap_call(kind, car_idx, car_number, gap, session_num, reader, frame):
    """同クラスの段階コールを実機で画面・録画と照合するための1行。"""
    log('REL GAP CHECK call kind=%s idx=%s car=%s gap=%.2f source=sdk_est_time session_num=%s session_time=%s frame=%s'
        % (kind, car_idx, car_number, gap, session_num, reader.read_double('SessionTime'), frame))


def _gap_check_event(standings_by_pos, class_pos, car_numbers, mc_context, *, session_num, session_time, frame):
    """画面のRelativeと並べて録画する比較行。値はコールの判定に使う相対秒差そのもの（無ければNone）。"""
    rows = []
    for side, pos in (('ahead', class_pos - 1), ('behind', class_pos + 1)):
        row = standings_by_pos.get(pos)
        if row:
            gap = row.get('signed_gap_s')
            rows.append({'side': side, 'car_idx': row.get('car_idx'), 'car_number': car_numbers.get(row.get('car_idx')),
                         'gap_s': None if gap is None else round(abs(gap), 2), 'source': None if gap is None else 'sdk_est_time'})
    faster = [(value['gap'], key[1], value.get('source')) for key, value in (mc_context or {}).items()]
    if faster:
        gap, idx, source = min(faster)
        rows.append({'side': 'faster_behind', 'car_idx': idx, 'car_number': car_numbers.get(idx),
                     'gap_s': round(gap, 2) if source == 'sdk_est_time' else None,
                     'source': source if source == 'sdk_est_time' else None})
    return {'type': 'gap_check', 'session_num': session_num, 'session_time': session_time,
            'source_frame_sequence': frame, 'rows': rows}


def _mc_message_en(cls, nearest, gaps, shape, clusters, stage):
    """英語キャラ用の文言。日本語はrenderer側で組む。nearest=None は数値なしの接近通知。"""
    tail = ''
    if nearest is None:
        return '%s closing from behind.' % cls
    if shape == 'train':
        return '%s, %d cars evenly spaced, first one %s behind.%s' % (cls, len(gaps), _fmt_gap(nearest), tail)
    if shape == 'pack':
        return '%s, %d together, %s behind.%s' % (cls, len(gaps), _fmt_gap(nearest), tail)
    if shape == 'split':
        return '%s, %s behind — %s.%s' % (cls, _fmt_gap(nearest),
                                          ' then '.join(str(c) for c in clusters) + ' in groups', tail)
    return '%s, %s behind.%s' % (cls, _fmt_gap(nearest), tail)

# ★v3 Codex P1：broadcast() 戻り値の三値契約。段階状態消費 / summary_sent の判定に使う。
BROADCAST_DISPATCHED = 'DISPATCHED'   # 実際に送信キューへ投入した
BROADCAST_HELD = 'HELD'               # 間合いゲートで pending へ保留（後で flush_radio が送る）
BROADCAST_DROPPED = 'DROPPED'         # 完全に破棄（activity/director/client 未接続）


def dispatch_pending_summary(pending_summary, summary_sent, dispatch_fn):
    """pending summaryを1回配送する純粋な状態遷移。

    dispatch_fn(event) は broadcast() と同じ三値契約を返す。
    DISPATCHEDの時だけ sent=True とpayload破棄を行い、HELD/DROPPEDなら同じpayloadを保持する。
    """
    if pending_summary is None or summary_sent:
        return pending_summary, summary_sent, None
    result = dispatch_fn(pending_summary)
    if result == BROADCAST_DISPATCHED:
        return None, True, result
    return pending_summary, False, result


# Shared informational channel. Critical faster-class stage 2 and P0 spotters
# never enter this budget. Scope is bound before canonical staging and checked
# again at actual dispatch, including held-radio delivery.
_gap_radio_budget = gap_call_policy_mod.InformationalGapBudget()
_mc_approach_latch = gap_call_policy_mod.MulticlassApproachLatch()
_mc_delivery_context = {}

def _is_gap_information(event):
    return event.get('type') == 'radio' and (event.get('trigger') == 'gap_trend'
        or event.get('trigger') == 'multiclass' and event.get('stage') == 1)

def _bind_gap_radio(event):
    if _is_gap_information(event):
        event.setdefault('gap_radio_scope', list(_gap_radio_budget.scope or ()))
        event.setdefault('observed_at', time.time())
    return event

def _commit_gap_radio_delivery(event):
    if _is_gap_information(event):_gap_radio_budget.delivered(time.time())
    if event.get('type')=='radio' and event.get('trigger')=='multiclass':
        # 隊列にいる別車は、この車の配送では報告済みにしない。
        _mc_approach_latch.delivered((event.get('class_name'),event.get('target_car_idx')),event.get('stage',0))
        pending=_gate_state.get('pending')
        if (event.get('stage')==2 and pending and pending.get('trigger')=='multiclass'
                and pending.get('stage')==1 and pending.get('class_name')==event.get('class_name')
                and pending.get('target_car_idx')==event.get('target_car_idx')):
            _gate_state['pending']=None

def _gap_information_fresh(event):
    if not _is_gap_information(event):return True
    if tuple(event.get('gap_radio_scope') or ()) != _gap_radio_budget.scope:return False
    observed=event.get('observed_at')
    if not isinstance(observed,(int,float)) or not 0<=time.time()-observed<=SPEAK_HOLD_MAX+.25:return False
    if event.get('trigger')=='multiclass':
        current=_mc_delivery_context.get((event.get('class_name'),event.get('target_car_idx')))
        if not current or not current.get('approaching'):return False
        spoken=event.get('delta')
        if spoken is not None:
            if current.get('source','sdk_est_time')!='sdk_est_time':return False
            if abs(current['gap']-spoken)>max(1.,current['gap']*.25):return False
    return True

def broadcast(event):
    """★v3 Codex P1：戻り値を 3値化。保留と破棄を区別できる契約。

    Returns:
      BROADCAST_DISPATCHED : dispatch 成功（送信キューへ投入完了）
      BROADCAST_HELD       : 間合いゲートで保留（flush_radio() が後で送る予定）
      BROADCAST_DROPPED    : 完全破棄（activity ゲート / director / client 未接続）

    段階状態消費（catchup_stage 等）は DISPATCHED のみで実施すべき。
    HELD は後で送信可能性があるため、二重発火防止のため呼び出し側で扱いを決める
    （現状 judge_call 系は GATEABLE_TRIGGERS に含まれないため HELD にならない）。

    戻り値は全て非空文字列なので truthy。呼び出し側は必ず定数と明示比較する。
    """
    # 316：60秒の共通枠で止めるのは通常のGAP変化通知だけ。速いクラスの準備コール(6秒)は車ごとの段階で重複を防ぐ。
    if _is_gap_information(event) and (not _gap_information_fresh(event)
            or (event.get('trigger') == 'gap_trend' and not _gap_radio_budget.allows(time.time()))):
        return BROADCAST_DROPPED
    # ★2026-07-26 Unit E0（Codex指示）：使用者非搭乗中は本人向け自動発話を抑止（最優先ゲート）。
    if not _activity_allows_broadcast(event):
        return BROADCAST_DROPPED
    # ★2026-07-20 director gate（優先度・ダッキング・予算）
    if not director_gate(event):
        return BROADCAST_DROPPED
    # ── 発話「間合い」ゲート ──
    try:
        # 上位クラス接近は6秒・3秒とも走行操作による保留の対象外。
        if (event.get('type') == 'radio' and event.get('trigger') in GATEABLE_TRIGGERS
                and not event.get('_admitted')
                and _gate_active and not _gate_window_ok):
            event['_admitted'] = True
            _gate_state['pending'] = event
            _gate_state['since'] = time.time()
            log("RADIO gate: hold %s (braking/cornering)" % event.get('trigger'))
            return BROADCAST_HELD
    except Exception:
        pass

    # 診断ログ
    try:
        et = event.get('type')
        if et == 'radio':
            log("RADIO -> trigger=%s time=%s diff=%s delta=%s reason=%s (lap timing check)" %
                (event.get('trigger'), event.get('time'), event.get('diff'), event.get('delta'), event.get('reason')))
        elif et == 'ptt':
            log("PTT event -> " + str(event.get('state')))
    except Exception:
        pass
    if not connected_clients or loop is None:
        return BROADCAST_DROPPED
    msg = json.dumps(event)
    asyncio.run_coroutine_threadsafe(_broadcast_async(msg), loop)
    _commit_gap_radio_delivery(event)
    return BROADCAST_DISPATCHED

# ── 発話タイミング「間合い」ゲート（Version A）──
# broadcast()の一点でゲート：GATEABLE_TRIGGERS(=よく喋るプロアクティブ無線)は、レース中に発話窓が
# 閉じてる(ブレーキ/コーナリング中)なら送らず最新1件だけ保留し、flush_radioが窓の開いた瞬間に送る。
# 安全直結(隣接車/クラッシュ/損傷等)や非radioイベントはゲート対象外＝常に即。窓状態はループが毎サイクル更新。
GATEABLE_TRIGGERS = frozenset({
    'personal_best', 'first_lap', 'session_best', 'lap_consistent', 'lap_time', 'lap_slow',
    'rolling_gap', 'gap_trend',
})
_gate_state = {'pending': None, 'since': 0.0}
_gate_window_ok = True
_gate_active = False        # ゲートを効かせる状況か（＝オントラック走行中。ピット/ガレージでは効かせない）

# A gap sentence can wait behind the steering/brake gate for up to four
# seconds.  During that wait the adjacent car can change, a contact can occur,
# or the current raw gap can move materially.  Build 279 replayed the old
# candidate after exactly those boundaries.  Keep the latest physical context
# next to the queue and revalidate at delivery, not only at generation.
_gap_live_context = {
    'generation': 0, 'session_key': None, 'updated_at': 0.0,
    'ahead_car_idx': None, 'behind_car_idx': None,
    'ahead_gap_s': None, 'behind_gap_s': None,
    'player_position': None, 'incident_count': None,
}

def _drop_pending_gap(reason):
    pending = _gate_state.get('pending')
    if pending and pending.get('trigger') == 'gap_trend':
        _gate_state['pending'] = None
        log('GAP_CANDIDATE_DISCARDED reason=%s' % reason)

def _update_gap_live_context(session_key, now, ahead_car_idx, behind_car_idx,
                             ahead_gap_s, behind_gap_s, player_position,
                             incident_count):
    previous = dict(_gap_live_context)
    boundary = None
    if previous.get('session_key') != session_key:
        boundary = 'session_changed'
    elif previous.get('ahead_car_idx') != ahead_car_idx:
        boundary = 'ahead_identity_changed'
    elif previous.get('behind_car_idx') != behind_car_idx:
        boundary = 'behind_identity_changed'
    elif (previous.get('incident_count') is not None and incident_count is not None
          and previous.get('incident_count') != incident_count):
        boundary = 'incident_changed'
    else:
        try:
            if (previous.get('player_position') is not None and player_position is not None
                    and abs(int(previous['player_position']) - int(player_position)) >= 2):
                boundary = 'position_jump'
        except (TypeError, ValueError):
            pass
    if boundary:
        _gap_live_context['generation'] = int(previous.get('generation') or 0) + 1
        _drop_pending_gap(boundary)
    _gap_live_context.update({
        'session_key': session_key, 'updated_at': float(now),
        'ahead_car_idx': ahead_car_idx, 'behind_car_idx': behind_car_idx,
        'ahead_gap_s': ahead_gap_s, 'behind_gap_s': behind_gap_s,
        'player_position': player_position, 'incident_count': incident_count,
    })
    return _gap_live_context['generation']

def _invalidate_gap_live_context(reason):
    _gap_live_context['generation'] = int(_gap_live_context.get('generation') or 0) + 1
    _gap_live_context['updated_at'] = time.time()
    _gap_live_context['ahead_car_idx'] = None
    _gap_live_context['behind_car_idx'] = None
    _gap_live_context['ahead_gap_s'] = None
    _gap_live_context['behind_gap_s'] = None
    _drop_pending_gap(reason)

def _gap_candidate_is_fresh(event, now=None):
    if not event or event.get('trigger') != 'gap_trend':
        return True, 'not_gap_trend'
    now = time.time() if now is None else float(now)
    try:
        observed_at = float(event.get('observed_at'))
    except (TypeError, ValueError):
        return False, 'missing_observed_at'
    if now - observed_at > SPEAK_HOLD_MAX + 0.25:
        return False, 'candidate_expired'
    if event.get('context_generation') != _gap_live_context.get('generation'):
        return False, 'context_generation_changed'
    direction = event.get('direction')
    if direction not in ('ahead', 'behind'):
        return False, 'invalid_direction'
    if event.get('car_idx') != _gap_live_context.get(direction + '_car_idx'):
        return False, 'adjacent_identity_changed'
    try:
        spoken_gap = float(event.get('gap_s'))
        current_gap = float(_gap_live_context.get(direction + '_gap_s'))
    except (TypeError, ValueError):
        return False, 'current_gap_unavailable'
    tolerance = max(1.0, abs(spoken_gap) * 0.25)
    if abs(current_gap - spoken_gap) > tolerance:
        return False, 'gap_changed_before_delivery'
    return True, 'fresh'

def _set_speak_gate(window_ok, active):
    global _gate_window_ok, _gate_active
    changed = (window_ok != _gate_window_ok or active != _gate_active)
    _gate_window_ok = window_ok
    _gate_active = active
    # renderer直結の会話回答・LLM戦略発話も同じ安全窓へ入れる。
    # 状態が変わった時だけ送り、毎tickのWebSocket floodingを避ける。
    if changed:
        broadcast({'type': 'speak_gate',
                   'window_ok': bool(window_ok),
                   'active': bool(active)})

def flush_radio():
    """毎サイクル呼ぶ。窓が開いてて保留があれば送る。古すぎたら破棄（陳腐化防止）。
    ★v3 Codex P1：broadcast() が三値を返すようになったが、flush_radio() は
    「ゲート通過済みの pending を送る」役割なので DISPATCHED 期待。HELD にはならない
    （_admitted=True で二重ゲート判定を skip する既存契約）。"""
    p = _gate_state.get('pending')
    if not p:
        return
    if _gate_window_ok:
        fresh, reason = _gap_candidate_is_fresh(p)
        if fresh and not _gap_information_fresh(p):fresh,reason=False,'information_scope_or_target_changed'
        if not fresh:
            log('GAP_CANDIDATE_DISCARDED reason=%s' % reason)
            _gate_state['pending'] = None
            return
        _gate_state['pending'] = None
        if broadcast(p)==BROADCAST_DISPATCHED:_commit_gap_radio_delivery(p)
    elif time.time() - _gate_state.get('since', 0.0) > SPEAK_HOLD_MAX:
        log("RADIO gate: dropped stale %s" % p.get('trigger'))
        _gate_state['pending'] = None

async def _broadcast_async(msg):
    dead = set()
    for client in connected_clients.copy():
        try:
            await client.send(msg)
        except Exception:
            dead.add(client)
    connected_clients.difference_update(dead)

class IRacingReader:
    # ヘッダーオフセットは irsdk_mem.py（共有・実走確認済み）から参照する。
    H_STATUS = irsdk_mem.H_STATUS
    H_SESSION_INFO_LEN = 16
    H_SESSION_INFO_OFFSET = 20
    H_SESSION_INFO_UPDATE = 12     # iRSDK header: sessionInfoUpdate（YAMLが更新されるたびに増える）。隣接16/20/24は実走確認済み、12自体は未確認
    H_NUM_VARS = irsdk_mem.H_NUM_VARS
    H_VAR_HEADER_OFFSET = irsdk_mem.H_VAR_HEADER_OFFSET
    H_NUM_BUF = irsdk_mem.H_NUM_BUF
    VARBUF_BASE = irsdk_mem.VARBUF_BASE
    VARBUF_STRIDE = irsdk_mem.VARBUF_STRIDE
    VAR_HEADER_SIZE = irsdk_mem.VAR_HEADER_SIZE
    VAR_NAME_OFF = irsdk_mem.VAR_NAME_OFF

    def __init__(self):
        self._k32 = None
        self._handle = None
        self._ptr = None
        self.var_cache = {}
        # ★2026-07-24 Codex差戻し対応 P1：_diag_last_signature はインスタンス属性。
        #   クラス属性だと再接続時に前回セッションの署名が残り、新規セッションで初回診断が抑止される。
        #   __init__ で必ずNone初期化し、Reader インスタンス生成の度に再診断できる契約を明示する。
        self._diag_last_signature = None
        self._diag_last_cap_verdict = None
        self._si_truncation_warned = None

    def is_open(self):
        return self._ptr is not None

    def open(self):
        # 共有メモリの開閉は irsdk_mem.py に一本化（argtypes欠落によるFFI破損の再発防止）。
        k32, h, ptr = irsdk_mem.open_shared_mem()
        if not ptr:
            return False  # iRacing未起動、または非Windows
        self._k32 = k32
        self._handle = h
        self._ptr = ptr
        return True

    def close(self):
        irsdk_mem.close_shared_mem(self._k32, self._handle, self._ptr)
        self._k32 = None
        self._ptr = None
        self._handle = None
        self.var_cache = {}
        # ★2026-07-24 Codex差戻し対応 P1：再接続時の診断状態初期化。
        #   close() で dedup 署名をリセット→次回接続で初回診断ログが必ず出る（契約）。
        self._diag_last_signature = None
        self._diag_last_cap_verdict = None
        self._si_truncation_warned = None

    def _bytes(self, offset, size):
        return ctypes.string_at(self._ptr + offset, size)

    def _read_int(self, off):
        return struct.unpack('i', self._bytes(off, 4))[0]

    def session_info_update(self):
        """U1：SessionInfo更新番号（header offset 12）。読めなければ None。"""
        try:
            if not self._ptr:
                return None
            return self._read_int(self.H_SESSION_INFO_UPDATE)
        except Exception:
            return None

    def is_active(self):
        if not self._ptr:
            return False
        try:
            return self._read_int(self.H_STATUS) == 1
        except Exception:
            return False

    def get_buf_offset(self):
        try:
            off, _tick = irsdk_mem.get_buf_offset(self._ptr)
            return off
        except Exception:
            return 0

    def find_var(self, name):
        if name in self.var_cache:
            return self.var_cache[name]
        if not self._ptr:
            return None
        try:
            num_vars = self._read_int(self.H_NUM_VARS)
            var_hdr_off = self._read_int(self.H_VAR_HEADER_OFFSET)
            for i in range(min(num_vars, 600)):
                base = var_hdr_off + i * self.VAR_HEADER_SIZE
                vh = self._bytes(base, self.VAR_HEADER_SIZE)
                if len(vh) < self.VAR_HEADER_SIZE:
                    break
                vtype = struct.unpack_from('i', vh, 0)[0]
                voffset = struct.unpack_from('i', vh, 4)[0]
                raw_name = vh[self.VAR_NAME_OFF:self.VAR_NAME_OFF + 32]
                vname = raw_name.split(b'\x00')[0].decode('utf-8', errors='ignore')
                if vname == name:
                    result = (vtype, voffset)
                    self.var_cache[name] = result
                    return result
        except Exception:
            pass
        return None

    def dump_temp_vars(self):
        """診断(2026-07-16)：名前に temp を含む全変数と実値をダンプ。タイヤ温度の正しい変数を
        推測ゼロで特定するため。tempCM(=39.4)が何で、接地面80℃を示す変数がどれかを実走で確認する。"""
        out = {}
        if not self._ptr:
            return out
        try:
            num_vars = self._read_int(self.H_NUM_VARS)
            var_hdr_off = self._read_int(self.H_VAR_HEADER_OFFSET)
            buf = self.get_buf_offset()
            for i in range(min(num_vars, 600)):
                base = var_hdr_off + i * self.VAR_HEADER_SIZE
                vh = self._bytes(base, self.VAR_HEADER_SIZE)
                if len(vh) < self.VAR_HEADER_SIZE:
                    break
                voffset = struct.unpack_from('i', vh, 4)[0]
                raw_name = vh[self.VAR_NAME_OFF:self.VAR_NAME_OFF + 32]
                vname = raw_name.split(b'\x00')[0].decode('utf-8', errors='ignore')
                if 'temp' in vname.lower():
                    try:
                        val = struct.unpack('f', self._bytes(buf + voffset, 4))[0]
                        out[vname] = round(val, 1)
                    except Exception:
                        out[vname] = None
        except Exception:
            pass
        return out

    # ★2026-07-20 型を見て読む（実走で発覚した重大バグの根治）
    #   find_var は (vtype, voffset) を返しているのに read_float/read_double が vtype を無視し、
    #   常に4バイト/8バイトで固定解釈していた。iRacing SDK の SessionTimeRemain は double(型5) なので、
    #   read_float で読むと8バイト値の下位4バイトだけを float として解釈＝ゴミ値になる。
    #   実害：timeRem が全周 0.0（たまに778.6のような"それっぽい値"）→ 残り周回推定が崩壊し、
    #        燃料の完走可否計算が壊れていた（Interlagos 2026-07-20 のログで確認）。
    #   SDK 型：0=char 1=bool 2=int 3=bitField 4=float 5=double
    IRSDK_FLOAT = 4
    IRSDK_DOUBLE = 5

    def _read_num(self, name):
        """宣言された型に従って数値を読む。型が分かるので float/double を取り違えない。"""
        info = self.find_var(name)
        if not info:
            return None
        vtype, voffset = info[0], info[1]
        addr = self.get_buf_offset() + voffset
        if vtype == self.IRSDK_DOUBLE:
            return struct.unpack('d', self._bytes(addr, 8))[0]
        if vtype == self.IRSDK_FLOAT:
            return struct.unpack('f', self._bytes(addr, 4))[0]
        if vtype in (2, 3):          # int / bitField
            return struct.unpack('i', self._bytes(addr, 4))[0]
        if vtype in (0, 1):          # char / bool
            return struct.unpack('b', self._bytes(addr, 1))[0]
        return None

    def read_float(self, name):
        try:
            return self._read_num(name)
        except Exception:
            return None

    def read_double(self, name):
        try:
            return self._read_num(name)
        except Exception:
            return None

    def read_int(self, name):
        try:
            info = self.find_var(name)
            if not info:
                return None
            return struct.unpack('i', self._bytes(self.get_buf_offset() + info[1], 4))[0]
        except Exception:
            return None

    def read_bool(self, name):
        try:
            info = self.find_var(name)
            if not info:
                return None
            return self._bytes(self.get_buf_offset() + info[1], 1)[0] != 0
        except Exception:
            return None

    def read_float_array(self, name, count=64):
        try:
            info = self.find_var(name)
            if not info:
                return None
            data = self._bytes(self.get_buf_offset() + info[1], 4 * count)
            return list(struct.unpack('f' * count, data))
        except Exception:
            return None

    def read_int_array(self, name, count=64):
        try:
            info = self.find_var(name)
            if not info:
                return None
            data = self._bytes(self.get_buf_offset() + info[1], 4 * count)
            return list(struct.unpack('i' * count, data))
        except Exception:
            return None

    # U1（全車snapshot）：CarIdx*配列を「同じ1世代」から読む。
    #   従来の read_*_array は呼ぶたびに最新tickのスロットを選び直すため、配列ごとに世代が違い得る。
    #   ここでは1スロットを選び、全配列を宣言された型・要素数どおりに読み、最後に同スロットのtickが変わっていないか確認する
    #   （変わっていれば読取中に上書き＝混在。3回まで再試行し、それでもダメなら consistent=False を返す）。
    #   型は宣言（vtype）どおり：bool配列(CarIdxOnPitRoad等)は1バイト/要素。4バイト固定で読むと隣の車の値が混ざる。
    #   要素数も変数ヘッダの宣言どおり（64未満なら残りは None＝欠測。隣の変数を読まない）。宣言は `declared` で返し、記録に残す。
    _FIELD_TYPE_FMT = {1: ('B', 1), 2: ('i', 4), 3: ('I', 4), 4: ('f', 4), 5: ('d', 8)}

    def _field_var_info(self, name):
        """(vtype, offset, count)。var_cache に同居させる（接続し直しの var_cache.clear() で一緒に消える）。"""
        key = '\x00field:' + name
        if key in self.var_cache:
            return self.var_cache[key]
        try:
            num_vars = self._read_int(self.H_NUM_VARS)
            var_hdr_off = self._read_int(self.H_VAR_HEADER_OFFSET)
            for i in range(min(num_vars, 600)):
                base = var_hdr_off + i * self.VAR_HEADER_SIZE
                vh = self._bytes(base, self.VAR_HEADER_SIZE)
                if len(vh) < self.VAR_HEADER_SIZE:
                    break
                vname = vh[self.VAR_NAME_OFF:self.VAR_NAME_OFF + 32].split(b'\x00')[0].decode('utf-8', errors='ignore')
                if vname == name:
                    result = (struct.unpack_from('i', vh, 0)[0], struct.unpack_from('i', vh, 4)[0], struct.unpack_from('i', vh, 8)[0])
                    self.var_cache[key] = result
                    return result
        except Exception:
            pass
        return None

    def read_field_arrays(self, names, count=64):
        try:
            if not self._ptr:
                return None
            for _attempt in range(3):
                off, tick, slot_base = irsdk_mem.get_buf_slot(self._ptr)
                if slot_base is None or tick <= 0:
                    return None
                arrays = {}
                declared = {}
                for name in names:
                    info = self._field_var_info(name)
                    if info:
                        declared[name] = [info[0], info[2]]
                    spec = self._FIELD_TYPE_FMT.get(info[0]) if info else None
                    n = min(count, info[2]) if info else 0
                    if not spec or n <= 0:
                        arrays[name] = None
                        continue
                    fmt, size = spec
                    data = self._bytes(off + info[1], size * n)
                    arrays[name] = list(struct.unpack(fmt * n, data)) if len(data) == size * n else None
                session_time = None
                st_info = self._field_var_info('SessionTime')
                if st_info:
                    declared['SessionTime'] = [st_info[0], st_info[2]]
                    if st_info[0] == self.IRSDK_DOUBLE:
                        session_time = struct.unpack('d', self._bytes(off + st_info[1], 8))[0]
                tick_after = irsdk_mem.read_int_at(self._ptr, slot_base)
                if tick_after == tick:
                    return {'tick': tick, 'arrays': arrays, 'session_time': session_time, 'consistent': True, 'attempts': _attempt + 1, 'declared': declared}
            return {'tick': tick, 'arrays': arrays, 'session_time': session_time, 'consistent': False, 'attempts': 3, 'declared': declared}
        except Exception:
            return None

    def read_session_info(self):
        try:
            si_len = self._read_int(self.H_SESSION_INFO_LEN)
            si_offset = self._read_int(self.H_SESSION_INFO_OFFSET)
            if si_len <= 0 or si_offset <= 0:
                return None
            # 40-car weekends can exceed the historical 200 KB operational
            # cap.  Read up to the already-audited diagnostic ceiling so late
            # result/roster sections are not silently truncated.
            _cap = self._DIAG_PROBE_MAX
            raw = self._bytes(si_offset, min(si_len, _cap))
            # ★2026-07-21 Codex指示R2「原因修正」：read-only診断（PowerShell不要・本体組み込み）。
            #   2026-07-21のMonza AIレース(約40台)でbridgeログが"drivers:1 / class空"を報告した。
            #   原因を推測せず、次回実走で①si_lenが200000キャップに達している(＝末尾切り詰めの疑い)
            #   ②実際にDrivers:ブロック内で何件parseできたかを突き合わせられるよう、生の長さを記録する。
            # ★8/18 St Petersburg 実走で、この警告が1セッション602回鳴った。
            #   原因：si_len は iRacing の **バッファサイズ**（524288固定）であって
            #   実データ長ではない。cap と比べれば常に真になる。
            #   同じログの extent 診断が答えを出していた：
            #     first_nul=13094 content_ends=13094 verdict=padded_after_cap
            #   ＝実データは13KBで終わっており、切り詰めは起きていない。
            #   7/21 Monza・7/24 Road America から持ち越した疑問はこれで決着。
            #   判定は「実データが cap に達したか」へ移す（下の extent 診断が確定させる）。
            self._last_si_len = si_len

            # ★2026-07-24 Unit 0（Codex指示・診断計装）：
            #   7/24 IMSA Road America 実走ログで si_len=524288 >= cap(200000) が連発したが、
            #   524288が iRacing のバッファ最大サイズなのか実データ長なのかが不明。
            #   実データが200KB内に収まっていて末尾がNULパディングなら現行cap で問題ないが、
            #   200KB を超えて実データが続いているなら Positions/DriverInfo末尾が失われる。
            #   ここでは cap を変えず、cap 超えの probe（診断のみ・上限400KB）で
            #   ①先頭NUL位置 ②必須キーの実バイト位置 ③cap内外どちらに落ちてるかを判定して吐く。
            #   probe結果が変化した時だけログ（毎フレームspamさせない）。
            self._diag_session_info_extent(si_offset, si_len, _cap)

            # 実データが cap に届いている時だけ警告する（＝本当に末尾が失われる時）。
            # verdict が変わった時だけ鳴らし、毎フレームのspamにしない。
            _verdict = self._diag_last_cap_verdict
            if _verdict == 'truncated_at_cap' and self._si_truncation_warned != _verdict:
                log("SESSION INFO DIAG: 実データが cap(%d) へ到達 — 末尾が切り詰められている "
                    "(si_len=%d verdict=%s)" % (_cap, si_len, _verdict))
            self._si_truncation_warned = _verdict

            return raw.decode('utf-8', errors='ignore')
        except Exception:
            return None

    # ── Unit 0 診断状態 ─────────────────────────────
    _DIAG_PROBE_MAX = 400000   # probeの上限バイト数（無条件si_len信用の防止・Codex指示）

    def _diag_session_info_extent(self, si_offset, si_len, cap):
        """Unit 0（Codex指示）診断専用：cap超えのprobeで実データ範囲と必須キー位置を確認する。
        cap自体は変更しない・operational readは既存動作のまま。probeが失敗しても本流に影響なし。

        ★2026-07-24 Codex差戻し対応 P0：共有メモリの物理境界を検証する。
        壊れた/遷移中のヘッダー値でマップ外を ctypes.string_at() すると Python 例外ではなく
        プロセスクラッシュになる（外側の try/except では守れない）。以下を全て検証してから probe：
          - si_offset > 0 かつ < MEM_SIZE
          - si_len > 0
          - probe_size = min(si_len, _DIAG_PROBE_MAX, MEM_SIZE - si_offset) > 0
        """
        # ★P0：物理境界の悪性値を弾く。1つでも失敗したら _bytes() を呼ばず即return。
        if si_offset is None or si_offset <= 0 or si_offset >= irsdk_mem.MEM_SIZE:
            return
        if si_len is None or si_len <= 0:
            return
        readable = irsdk_mem.MEM_SIZE - si_offset   # マップ内で残っている読み取り可能バイト数
        probe_size = min(si_len, self._DIAG_PROBE_MAX, readable)
        if probe_size <= 0:
            return
        try:
            probe = self._bytes(si_offset, probe_size)
            report = analyze_session_info_extent(probe, cap=cap, si_len_reported=si_len)
            # ★P1 dedup 署名は診断項目を網羅：Positions・CarScreenName先頭/末尾・si_len・probe_size を含む。
            #   PositionsがCap内→外へ移動したら新しい診断ログが出ること。
            _csn = report['key_positions'].get('CarScreenName:', [])
            sig = (
                si_len,
                probe_size,
                report['first_nul_pos'],
                report['content_ends_at'],
                report['cap_verdict'],
                report['key_positions'].get('DriverInfo:'),
                report['key_positions'].get('SessionResults:'),
                report['key_positions'].get('Sessions:'),
                report['key_positions'].get('Positions:'),
                _csn[0] if _csn else None,
                _csn[-1] if _csn else None,
                len(_csn),
            )
            if sig == self._diag_last_signature:
                return
            self._diag_last_signature = sig
            self._diag_last_cap_verdict = report['cap_verdict']
            log("SESSION INFO EXTENT DIAG: si_len=%d probe=%d first_nul=%s content_ends=%s cap=%d verdict=%s" % (
                si_len, probe_size,
                str(report['first_nul_pos']), str(report['content_ends_at']),
                cap, report['cap_verdict']))
            for key, pos in report['key_positions'].items():
                if key == 'CarScreenName:':
                    csn_verdict = key_list_within_cap_verdict(pos, cap)
                    log("SESSION INFO EXTENT DIAG:   %s occurrences=%d first=%s last=%s within_cap=%s" % (
                        key, len(pos),
                        str(pos[0]) if pos else 'None',
                        str(pos[-1]) if pos else 'None',
                        csn_verdict))
                else:
                    log("SESSION INFO EXTENT DIAG:   %s pos=%s within_cap=%s" % (
                        key, str(pos), key_within_cap_verdict(pos, cap)))
        except Exception as _e:
            log("SESSION INFO EXTENT DIAG error: " + str(_e))


def key_within_cap_verdict(pos, cap):
    """★2026-07-24 Codex差戻し対応 P1：単一キーの cap 境界判定を純粋関数化。
    cap バイト読むと index 0..cap-1 が読める。position=cap のキーは範囲外なので p < cap で判定。

    Args:
      pos: キーの先頭バイト位置（None=未検出）
      cap: operational read cap
    Returns:
      'not_found' | 'yes' | 'no'
    """
    if pos is None:
        return 'not_found'
    return 'yes' if pos < cap else 'no'


def key_list_within_cap_verdict(positions, cap):
    """★2026-07-24 Codex差戻し対応 P1/P2：複数出現キー（CarScreenName等）の cap 境界判定を純粋関数化。

    P1：キー位置は < cap で判定（p=cap は cap 外）。
    P2：0件は 'mixed' でなく 'not_found' を返す（誤解を招く表示を防ぐ）。

    Args:
      positions: キーの先頭バイト位置のリスト（[]=未検出）
      cap: operational read cap
    Returns:
      'not_found' : 0件
      'all'       : 全件 cap 内
      'none'      : 全件 cap 外
      'mixed'     : cap 内外が混在
    """
    if not positions:
        return 'not_found'
    if all(p < cap for p in positions):
        return 'all'
    if all(p >= cap for p in positions):
        return 'none'
    return 'mixed'


def analyze_session_info_extent(raw_bytes, cap=200000, si_len_reported=None):
    """★2026-07-24 Unit 0（Codex指示）：SessionInfo生バイト列の実データ範囲と必須キー位置を解析する純粋関数。
    poll_iracing()/read_session_info()から呼ばれる本番コード。単体テストからも直接呼べる。

    診断のみ。何も改変しない・何も判断しない（cap拡張や再読み取りはこの関数の責務外）。

    ★2026-07-24 Codex差戻し対応：
      P1：NUL終端後の古いメモリまでキー検索する誤動作を修正。検索対象は raw_bytes[:content_ends_at]
          に限定する（前セッションの残骸が偽検出されないため）。
      P2：cap境界のoff-by-one。content_ends_at == cap は raw[:cap] に実データが全部収まっているので
          safe/padded 側に含める。< cap ではなく <= cap を安全境界とする。

    Args:
      raw_bytes: SessionInfo領域から probe した生バイト列（呼び出し側で上限を明示）
      cap: 現行の operational read cap（200000）。判定にのみ使用
      si_len_reported: iRacing 側が報告した si_len（int）。verdict の判定に使う

    Returns:
      dict {
        'raw_bytes_analyzed': int,
        'si_len_reported': int|None,
        'first_nul_pos': int|None,     # 先頭NULの位置（None=raw内にNULが無い）
        'last_nonzero_pos': int|None,  # 最後の非ゼロバイトの位置
        'content_ends_at': int,        # 実データの終端推定
                                       # (first_nul_posがあればそこ・無ければraw末尾)
        'key_positions': {             # 必須キーの先頭バイト位置（content_ends_at 以降は検索対象外）
          'DriverInfo:': int|None,
          'SessionResults:': int|None,
          'Sessions:': int|None,
          'Positions:': int|None,
          'CarScreenName:': [int]      # 複数出現の全リスト
        },
        'cap_verdict': str             # 'safe' / 'padded_after_cap' / 'truncated_at_cap' / 'no_content'
      }

    verdict の定義（<= 境界を採用・実データが raw[:cap] に完全に収まるかで判定）:
      'safe'                 : content_ends_at <= cap かつ si_len_reported が cap 未満
                              （実データが cap 内に収まっており、si_len も cap 未満）
      'padded_after_cap'     : content_ends_at <= cap かつ si_len_reported >= cap
                              （実データは cap 内で終わっており、cap超えは NUL パディング）
      'truncated_at_cap'     : content_ends_at > cap（実データが cap を超えて続いている・末尾が失われている）
      'no_content'           : rawが空、または最初のバイトが 0（実データなし）
    """
    result = {
        'raw_bytes_analyzed': len(raw_bytes),
        'si_len_reported': si_len_reported,
        'first_nul_pos': None,
        'last_nonzero_pos': None,
        'content_ends_at': 0,
        'key_positions': {
            'DriverInfo:': None,
            'SessionResults:': None,
            'Sessions:': None,
            'Positions:': None,
            'CarScreenName:': [],
        },
        'cap_verdict': 'no_content',
    }
    if not raw_bytes:
        return result

    # 先頭NUL位置
    nul_pos = raw_bytes.find(b'\x00')
    result['first_nul_pos'] = nul_pos if nul_pos >= 0 else None

    # 最後の非ゼロバイト位置（末尾からNUL連続をスキップして探す）
    last_nz = None
    for i in range(len(raw_bytes) - 1, -1, -1):
        if raw_bytes[i] != 0:
            last_nz = i
            break
    result['last_nonzero_pos'] = last_nz

    # 実データの終端推定
    if nul_pos == 0 and last_nz is None:
        result['content_ends_at'] = 0
    elif nul_pos is not None and nul_pos >= 0:
        result['content_ends_at'] = nul_pos
    else:
        result['content_ends_at'] = len(raw_bytes)

    # ★P1：キー検索は content_ends_at で切ったバイト列のみを対象にする。
    #   NUL 以降に前セッションの残骸が残っていても、それは今の実データではないので偽検出を防ぐ。
    content_bytes = raw_bytes[:result['content_ends_at']]

    # 必須キーの位置探索（content_bytes 内のみ）
    for key in ('DriverInfo:', 'SessionResults:', 'Sessions:', 'Positions:'):
        pos = content_bytes.find(key.encode('ascii'))
        result['key_positions'][key] = pos if pos >= 0 else None

    # CarScreenName は複数車分あるので全出現位置を集める（content_bytes 内のみ）
    csn_key = b'CarScreenName:'
    positions = []
    start = 0
    while True:
        p = content_bytes.find(csn_key, start)
        if p < 0:
            break
        positions.append(p)
        start = p + len(csn_key)
    result['key_positions']['CarScreenName:'] = positions

    # ★P2：cap verdict の判定（<= 境界を採用）。
    #   content_ends_at == cap は raw[:cap] に実データが全部入っているので safe/padded 側に含める。
    if result['content_ends_at'] == 0:
        result['cap_verdict'] = 'no_content'
    elif result['content_ends_at'] <= cap:
        # 実データが cap 内で終わっている
        if si_len_reported is not None and si_len_reported >= cap:
            result['cap_verdict'] = 'padded_after_cap'
        else:
            result['cap_verdict'] = 'safe'
    else:
        # 実データが cap を超えて続いている
        result['cap_verdict'] = 'truncated_at_cap'

    return result


def _field_roster_refresh(reader, fallback_id):
    """U1：名簿(と race_instance_id)だけを読み直す。更新番号→YAML→更新番号の2回読みが一致した時だけ採用（読取中に更新されたら None）。
    既存の SessionInfo 解析（poll の約10秒ごと）の状態には一切触れない。"""
    u0 = reader.session_info_update()
    yaml_str = reader.read_session_info()
    u1 = reader.session_info_update()
    if not yaml_str:
        return None
    if u0 is not None and u1 != u0:
        return None
    inf = parse_session_info(yaml_str)
    return {'drivers': inf.get('drivers'), 'race_id': resolve_race_instance_id(inf, fallback_id),
            'session_num': reader.read_int('SessionNum'), 'update': u0}


def refuel_setting_l(requested_add_l, max_setting_l):
    """給油の設定値(L)。このsessionの許可上限が分かる時だけ。分からなければ None（量を作らない）。"""
    if max_setting_l is None:
        return None
    return min(int(math.ceil(max(0.0, requested_add_l or 0.0))), max_setting_l)


def capacity_unknown_stop_fields(effective_capacity_l, fuel_strategy, current_lap, fuel_level_l, lap_dist_pct):
    """R-B314-15：このsessionの許可容量が未取得で燃料がゴールまで届かない時に、燃料警告へ足す項目。

    入庫期限の参考周と、予備を残してそこまで走れるか。
    容量が分かる時（停止案・BOXの判定が別にある）や、足りる・分からない時は空。
    """
    if refuel_setting_l(0.0, effective_capacity_l) is not None:
        return {}
    fs = fuel_strategy if isinstance(fuel_strategy, dict) else {}
    margin = fs.get('margin_l')
    if not isinstance(margin, (int, float)) or margin >= 0:
        return {}
    reference = strategy_options_mod.reference_stop_lap(
        current_lap=int(current_lap) if isinstance(current_lap, (int, float)) else None,
        fuel_level_l=fuel_level_l, avg_fuel_per_lap_l=fs.get('avg_fuel_per_lap'),
        crossings_to_finish=fs.get('estimated_crossings_to_finish'),
        reserve_l=fs.get('reserve_l', 0.5), lap_dist_pct=lap_dist_pct)
    if reference is None:
        return {}
    return {'reference_pit_lap': reference[0], 'reference_pit_reachable': reference[1]}


def session_fuel_capacity_l(info):
    """このsessionで許可された燃料容量(L)。物理容量×許可割合が両方取れた時だけ。

    Owner 2026-11-29：短時間の公式レースは満タンの一部しか積めない。許可割合が取れない時に
    物理容量を使うと制限を無視するので、未取得（None）のまま扱う（物理容量は別項目で保持する）。
    """
    value = info.get('effective_fuel_capacity_l') if isinstance(info, dict) else None
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def parse_session_info(yaml_str):
    result = {}
    if not yaml_str:
        return result
    try:
        # Private setup evidence: expose only a stable hash, never raw values.
        _setup_lines, _in_setup = [], False
        for _line in yaml_str.split('\n'):
            if _line.strip().startswith('CarSetup:'):
                _in_setup = True
            if _in_setup:
                if (_line and not _line[0].isspace() and ':' in _line
                        and not _line.strip().startswith('CarSetup:')):
                    break
                _setup_lines.append(_line.rstrip())
        if len(_setup_lines) > 1:
            _setup_payload = '\n'.join(_setup_lines).encode('utf-8', 'replace')
            result['setup_fingerprint'] = hashlib.sha256(_setup_payload).hexdigest()[:16]
            result['setup_available'] = True
        else:
            result['setup_available'] = False
        # Track name
        for line in yaml_str.split('\n'):
            line = line.strip()
            if line.startswith('TrackLength:'):
                # ★2026-07-20 ピットボックスまでの距離換算用（例 "TrackLength: 5.793 km"）
                try:
                    _tl = line.split(':',1)[1].strip().split()[0]
                    result['track_length_m'] = float(_tl) * 1000.0
                except Exception:
                    pass
            elif line.startswith('DriverPitTrkPct:'):
                # 320 P-1：SDKのストール位置（参考値）。実停車位置と照合するためログに出すだけで、案内には使わない。
                try:
                    result['driver_pit_trk_pct'] = float(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif line.startswith('TrackName:'):
                result['track'] = line.split(':', 1)[1].strip()
            elif line.startswith('TrackDisplayName:'):
                result['track_display'] = line.split(':', 1)[1].strip()
            elif line.startswith('TrackConfigName:'):
                result['track_layout'] = line.split(':', 1)[1].strip()
            elif line.startswith('EventType:'):
                result['event_type'] = line.split(':', 1)[1].strip()
            elif line.startswith('SeriesID:'):
                try:
                    result['series_id'] = int(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            # ★2026-09-17 MD#9残件（Codex指摘）：decision_idはsnapshot_id
            #   （recalc:<reason>:<session_num>:<lap>）＋lap＋内容hashから作るが、
            #   別レースでも同じsession_num・同じlap・同じPlan条件になり得る——
            #   実測でIDが衝突し、過去レースと今回の判断・結果が混ざる。iRacingが
            #   割り当てるレース固有ID（WeekendInfoの`SubSessionID`——同じ参加中は
            #   Practice/Qualify/Raceを通じて安定し、別の参加では必ず別値になる）を
            #   decision_idへ含める。オフライン/プライベートlobby等では-1や欠落が
            #   あり得るため`SessionID`（ホストセッションID）へフォールバックする。
            elif line.startswith('SubSessionID:'):
                try:
                    result['sub_session_id'] = int(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif line.startswith('SessionID:'):
                try:
                    result['weekend_session_id'] = int(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif line.startswith('SeasonID:'):
                try:
                    result['season_id'] = int(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif line.startswith('RaceWeek:'):
                try:
                    result['race_week'] = int(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif line.startswith('Official:'):
                result['official'] = line.split(':', 1)[1].strip().lower() in ('1', 'true')
            elif line.startswith('IsFixedSetup:'):
                result['is_fixed_setup'] = line.split(':', 1)[1].strip().lower() in ('1', 'true')
            elif line.startswith('DriverCarFuelMaxLtr:'):
                try:
                    result['driver_car_fuel_max_ltr'] = float(line.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif line.startswith('DriverCarMaxFuelPct:'):
                try:
                    result['driver_car_max_fuel_pct'] = float(line.split(':', 1)[1].strip())
                except Exception:
                    pass

        # iRacingの車両物理タンク容量と、シリーズ/Fixed setupで許可された割合を分離する。
        # DriverCarMaxFuelPct は通常0..1だが、将来/SDK差で0..100表記でも安全に扱う。
        _physical_l = result.get('driver_car_fuel_max_ltr')
        _allowed_pct = result.get('driver_car_max_fuel_pct')
        if isinstance(_physical_l, (int, float)) and _physical_l > 0:
            result['physical_tank_capacity_l'] = round(float(_physical_l), 3)
            if isinstance(_allowed_pct, (int, float)) and _allowed_pct > 0:
                _ratio = float(_allowed_pct) / 100.0 if _allowed_pct > 1.0 else float(_allowed_pct)
                if 0 < _ratio <= 1.0:
                    result['session_fuel_limit_ratio'] = round(_ratio, 6)
                    result['effective_fuel_capacity_l'] = round(float(_physical_l) * _ratio, 3)

        # Parse Sessions list. EventType is the weekend type, not the active session.
        #   EventTypeは"週末イベント全体の種別"(Race週末なら予選中でも Race)なので当てにならない。
        #   現在走ってるセッションの種別は SessionNum で Sessions リストを引く必要がある。
        sessions = {}
        session_details = {}
        cur_snum = None
        for line in yaml_str.split('\n'):
            s = line.strip()
            if s.startswith('- SessionNum:'):
                try:
                    cur_snum = int(s.split(':', 1)[1].strip())
                    session_details.setdefault(cur_snum, {})
                except:
                    cur_snum = None
            elif s.startswith('SessionType:') and cur_snum is not None:
                sessions[cur_snum] = s.split(':', 1)[1].strip()
                session_details[cur_snum]['session_type'] = sessions[cur_snum]
            elif s.startswith('SessionLaps:') and cur_snum is not None:
                raw = s.split(':', 1)[1].strip().strip('"').strip("'")
                try:
                    session_details[cur_snum]['session_laps'] = int(raw)
                except Exception:
                    if raw:
                        session_details[cur_snum]['session_laps_text'] = raw
            elif s.startswith('SessionTime:') and cur_snum is not None:
                session_details[cur_snum]['session_time'] = s.split(':', 1)[1].strip().strip('"').strip("'")
        result['sessions'] = sessions
        result['session_details'] = session_details

        # Parse each Sessions[n].ResultsPositions table.  iRacing does not
        # expose a required top-level `SessionResults:` block; race results
        # normally live inside the active session item.
        session_results = {}
        result_session_num = None
        in_results = False
        results_indent = None
        current_position = None
        for line in yaml_str.split('\n'):
            stripped = line.strip()
            indent = len(line) - len(line.lstrip())
            if stripped.startswith('- SessionNum:'):
                if current_position is not None and result_session_num is not None:
                    session_results.setdefault(result_session_num, []).append(current_position)
                current_position = None
                in_results = False
                try:
                    result_session_num = int(stripped.split(':', 1)[1].strip())
                except Exception:
                    result_session_num = None
                continue
            if stripped.startswith('ResultsPositions:') and result_session_num is not None:
                in_results = True
                results_indent = indent
                current_position = None
                continue
            if not in_results:
                continue
            if (stripped and indent <= results_indent
                    and not stripped.startswith('- Position:')):
                if current_position is not None:
                    session_results.setdefault(result_session_num, []).append(current_position)
                current_position = None
                in_results = False
                continue
            if stripped.startswith('- Position:'):
                if current_position is not None:
                    session_results.setdefault(result_session_num, []).append(current_position)
                current_position = {}
                try:
                    current_position['position_zero'] = int(stripped.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif current_position is not None and stripped.startswith('ClassPosition:'):
                try:
                    current_position['class_position_zero'] = int(stripped.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif current_position is not None and stripped.startswith('CarIdx:'):
                try:
                    current_position['car_idx'] = int(stripped.split(':', 1)[1].strip())
                except Exception:
                    pass
            elif current_position is not None and stripped.startswith('LapsComplete:'):
                try:
                    current_position['laps_complete'] = int(stripped.split(':', 1)[1].strip())
                except Exception:
                    pass
        if current_position is not None and result_session_num is not None:
            session_results.setdefault(result_session_num, []).append(current_position)
        result['session_results'] = session_results

        # Parse drivers for iRating and SOF
        drivers = []
        in_drivers = False
        current_driver = {}
        player_car_idx = -1

        for line in yaml_str.split('\n'):
            stripped = line.strip()
            if 'Drivers:' in line and stripped.startswith('Drivers:'):
                in_drivers = True
                continue
            if in_drivers:
                # ★2026-07-21 Codex指示R2「原因修正」：このブロックには終端検出が無く、YAMLの
                #   最後まで in_drivers=True のままだった。Drivers:より後のトップレベルキー
                #   （インデント無し行）に達したら抜ける。次の行が別セクションの同名フィールド
                #   （例：他のリストのIRating:等）を最後のdriverへ誤って上書きする事故を防ぐ
                #   （SplitTimeInfo:ブロックの終端検出＝この関数の別の場所と同じパターン）。
                if line and stripped and not line[0].isspace() and ':' in stripped and not stripped.startswith('-'):
                    in_drivers = False
                    if current_driver:
                        drivers.append(current_driver)
                        current_driver = {}
                    continue
                if stripped.startswith('- CarIdx:'):
                    if current_driver:
                        drivers.append(current_driver)
                    current_driver = {'car_idx': int(stripped.split(':')[1].strip())}
                elif stripped.startswith('IRating:'):
                    try:
                        current_driver['irating'] = int(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('LicLevel:'):
                    try:
                        current_driver['lic_level'] = int(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('LicSubLevel:'):
                    try:
                        current_driver['lic_sublevel'] = int(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('UserName:'):
                    current_driver['name'] = stripped.split(':', 1)[1].strip()
                elif stripped.startswith('CarNumber:'):
                    current_driver['car_number'] = stripped.split(':', 1)[1].strip().strip('"').strip("'")
                elif stripped.startswith('IsSpectator:'):
                    try:
                        current_driver['spectator'] = int(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('CarIsPaceCar:'):
                    current_driver['pace_car'] = stripped.split(':', 1)[1].strip().lower() in ('1', 'true')
                elif stripped.startswith('CarClassID:'):
                    try:
                        current_driver['class_id'] = int(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('CarClassShortName:'):
                    current_driver['class_name'] = stripped.split(':', 1)[1].strip()
                elif stripped.startswith('CarScreenName:'):
                    current_driver['car_model'] = (
                        stripped.split(':', 1)[1].strip()
                        .strip('"').strip("'"))
                elif stripped.startswith('CarClassEstLapTime:'):
                    try:
                        current_driver['class_est_lap_s'] = float(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('CarClassRelSpeed:'):
                    try:
                        current_driver['class_rel_speed'] = int(stripped.split(':')[1].strip())
                    except:
                        pass
                elif stripped.startswith('UserID:'):
                    # ★P0-3根本原因修正（2026-09-11 実走Gate 8不合格で判明）：
                    #   旧コードは'CustID'というキーを探していたが、9/11実走の
                    #   DriverInfo.Drivers[]では一度も出現せず、cust_idが常に未設定
                    #   だった（実走ログ review/local-evidence/20260911/ で確認）。
                    #   コミュニティ資料 https://sajax.github.io/irsdkdocs/yaml/driverinfo.html
                    #   のフィールド一覧には'UserID'はあるが'CustID'は無く、これが
                    #   一致する。iRacing社の公式仕様書ではなく参考情報として扱う。
                    #   「現在のドライバーが不明」を実走全編で返し続けていた根本原因。
                    try:
                        current_driver['cust_id'] = int(stripped.split(':')[1].strip())
                    except:
                        pass

        if current_driver:
            drivers.append(current_driver)

        # Get player car idx（iRacingの正式名は DriverCarIdx。PlayerCarIdxもフォールバック）
        for line in yaml_str.split('\n'):
            s = line.strip()
            if s.startswith('DriverCarIdx:'):
                try:
                    player_car_idx = int(s.split(':')[1].strip())
                    break
                except:
                    pass
        if player_car_idx < 0:
            for line in yaml_str.split('\n'):
                if 'PlayerCarIdx:' in line:
                    try:
                        player_car_idx = int(line.split(':')[1].strip())
                    except:
                        pass
                    break

        # Entry list authority and SOF have different membership rules:
        # AI cars can have no iRating but still occupy a real grid slot. Count every
        # non-spectator, non-pace-car entry; use rated humans only for SOF.
        entry_drivers = [
            d for d in drivers
            if d.get('spectator', 0) == 0
            and not d.get('pace_car', False)
            and str(d.get('name', '')).strip().lower() not in ('pace car', 'safety car')
        ]
        rated_drivers = [d for d in entry_drivers if d.get('irating', 0) > 0]
        if entry_drivers:
            result['num_drivers'] = len(entry_drivers)
            class_counts = {}
            for d in entry_drivers:
                class_name = str(d.get('class_name') or '').strip()
                if class_name:
                    class_counts[class_name] = class_counts.get(class_name, 0) + 1
            result['class_entry_counts'] = class_counts
        if rated_drivers:
            sof = int(sum(d['irating'] for d in rated_drivers) / len(rated_drivers))
            result['sof'] = sof

        # Store drivers and player_car_idx for class map
        result['drivers'] = drivers
        result['player_car_idx'] = player_car_idx

        # Get player info
        player = next((d for d in drivers if d.get('car_idx') == player_car_idx), None)
        if player:
            result['player_irating'] = player.get('irating', 0)
            result['player_car_class'] = player.get('class_name', '')  # 例"GT3"。記憶のキー(コース×車種)に使う
            result['player_car_model'] = player.get('car_model', '')
            result['player_cust_id'] = player.get('cust_id')  # ★P0-2：YAML上のフィールド名は'UserID'（'CustID'ではない）。cust_idはBridge内部名
            lic_level = player.get('lic_level', 0)
            lic_sublevel = player.get('lic_sublevel', 0)
            # Convert to SR display (e.g., B 4.50)
            lic_names = {1: 'R', 2: 'D', 3: 'C', 4: 'B', 5: 'A'}
            lic_name = lic_names.get(lic_level, '?')
            sr_value = round(lic_sublevel / 100, 2)
            result['safety_rating'] = lic_name + ' ' + str(sr_value)
            result['safety_rating_raw'] = sr_value
            result['player_class_entry_count'] = result.get('class_entry_counts', {}).get(
                player.get('class_name', ''), 0)

        # QualifyResultsInfo is authoritative only when the player's row contains a
        # positive lap time. Never reinterpret live Position or iRating as a grid result.
        qualify_results = []
        in_qualify_results = False
        current_result = {}
        for line in yaml_str.split('\n'):
            s = line.strip()
            if s.startswith('QualifyResultsInfo:'):
                in_qualify_results = True
                continue
            if in_qualify_results:
                if line and s and not line[0].isspace() and ':' in s:
                    if current_result:
                        qualify_results.append(current_result)
                        current_result = {}
                    break
                if s.startswith('- Position:'):
                    if current_result:
                        qualify_results.append(current_result)
                    current_result = {}
                    try:
                        current_result['position_zero'] = int(s.split(':', 1)[1].strip())
                    except Exception:
                        pass
                elif s.startswith('ClassPosition:'):
                    try:
                        current_result['class_position_zero'] = int(s.split(':', 1)[1].strip())
                    except Exception:
                        pass
                elif s.startswith('CarIdx:'):
                    try:
                        current_result['car_idx'] = int(s.split(':', 1)[1].strip())
                    except Exception:
                        pass
                elif s.startswith('FastestTime:'):
                    try:
                        current_result['fastest_time'] = float(s.split(':', 1)[1].strip())
                    except Exception:
                        pass
        if in_qualify_results and current_result:
            qualify_results.append(current_result)
        player_qual = next((q for q in qualify_results if q.get('car_idx') == player_car_idx), None)
        if player_qual and player_qual.get('fastest_time', -1) > 0:
            # Do not assume whether SDK Position fields are zero- or one-based.
            # A zero row proves zero-based. Without one, position stays unavailable
            # until a real dump establishes a stronger contract.
            overall_zero_based = any(q.get('position_zero') == 0 for q in qualify_results)
            player_class = player.get('class_name', '') if player else ''
            class_zero_based = any(
                q.get('class_position_zero') == 0
                and next((d for d in drivers if d.get('car_idx') == q.get('car_idx')), {}).get('class_name', '') == player_class
                for q in qualify_results)
            result['qualifying_result'] = {
                'status': 'valid',
                'mixed_classes': len(result.get('class_entry_counts', {})) > 1,
                'overall_position': player_qual.get('position_zero', -1) + 1
                    if overall_zero_based and player_qual.get('position_zero', -1) >= 0 else None,
                'class_position': player_qual.get('class_position_zero', -1) + 1
                    if class_zero_based and player_qual.get('class_position_zero', -1) >= 0 else None,
                'fastest_time': player_qual['fastest_time'],
                'source': 'QualifyResultsInfo',
                'position_base_verified': overall_zero_based,
                'class_position_base_verified': class_zero_based
            }
        elif in_qualify_results:
            result['qualifying_result'] = {
                'status': 'no_valid_time',
                'overall_position': None,
                'class_position': None,
                'fastest_time': None,
                'source': 'QualifyResultsInfo'
            }
        else:
            result['qualifying_result'] = {
                'status': 'unavailable',
                'overall_position': None,
                'class_position': None,
                'fastest_time': None,
                'source': None
            }

        # セクター構成（SplitTimeInfo > Sectors > SectorStartPct）
        sectors = []
        in_split = False
        for line in yaml_str.split('\n'):
            s = line.strip()
            if s.startswith('SplitTimeInfo:'):
                in_split = True
                continue
            if in_split:
                if s.startswith('SectorStartPct:'):
                    try:
                        sectors.append(float(s.split(':', 1)[1].strip()))
                    except:
                        pass
                # SplitTimeInfoブロックの終わり（次のトップレベルキー）で抜ける
                elif s and not s.startswith('-') and not s.startswith('Sector') and ':' in s and not line.startswith(' '):
                    in_split = False
        if sectors:
            result['sectors'] = sorted(sectors)
            result['num_sectors'] = len(sectors)

    except Exception as e:
        print('Session info parse error:', e)

    return result


def fmt_time(seconds):
    if seconds is None or seconds <= 0:
        return None
    m = int(seconds / 60)
    s = seconds % 60
    return "%d:%06.3f" % (m, s)

def fmt_radio(seconds):
    # 表示用の完全なラップタイム。分を落とすと 1:48.121 が 48.121 に見え、
    # 予選/決勝の証拠としても曖昧になる。TTS向けの「1分48秒121」変換はrendererで分離する。
    if seconds is None or seconds <= 0:
        return None
    return fmt_time(seconds) if seconds >= 60 else "%.3f" % seconds


def session_time_to_seconds(value):
    """Parse explicit SessionInfo duration strings without guessing.

    iRacing SessionInfo has appeared as ``20 min``, ``1200 sec`` and
    ``20:00.000``.  All three are explicit session contracts, not an
    inference from a live clock.
    The latter is a duration, not a wall-clock inference, so accepting it is
    safe.  Bare numbers and lap-count strings remain invalid on purpose.
    """
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:min|minute|minutes)\s*', value, re.I)
    if match:
        seconds = float(match.group(1)) * 60.0
        return round(seconds, 3) if 0 < seconds < 100000 else None
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:sec|second|seconds)\s*', value, re.I)
    if match:
        seconds = float(match.group(1))
        return round(seconds, 3) if 0 < seconds < 100000 else None
    # Explicit MM:SS(.mmm) or HH:MM:SS(.mmm), as supplied by SessionInfo.
    clock = re.fullmatch(
        r'\s*(?:(\d+):)?(\d{1,2}):(\d{2}(?:\.\d+)?)\s*', value)
    if not clock:
        return None
    hours = int(clock.group(1) or 0)
    minutes = int(clock.group(2))
    seconds_part = float(clock.group(3))
    if minutes >= 60 or seconds_part >= 60:
        return None
    seconds = hours * 3600.0 + minutes * 60.0 + seconds_part
    return round(seconds, 3) if 0 < seconds < 100000 else None


def classify_race_clock(is_race_session, lap, laps_total, time_remaining):
    """Classify lap-count vs timed-race authority on every telemetry poll.

    This must be safe before the first completed lap.  Build 242/243 computed
    the same values only inside ``lap_time_changed`` and then referenced them
    from the first ``telemetry_live`` snapshot, killing the polling thread with
    UnboundLocalError before any lap could complete.

    ``lap`` is 1-indexed (the driver is currently running lap 1 through
    ``laps_total``; ``remaining = laps_total - lap`` is "how many more laps
    after this one", which is 0 on the final lap).  Codex P1 (2026-09-07,
    third round): the previous bound was ``laps_total > lap + 1``, a margin
    that was meant to distrust ``laps_total`` when it sits implausibly close
    to ``lap`` but instead invalidated the *last two laps of every real
    lap-count race* -- at lap 29/30 of a 30-lap race this flipped
    ``is_time_race`` True and routed Final Lap / remaining-laps / pit-plan
    ceiling through the timed-race path with no lap-count authority left.
    The floor is simply that ``laps_total`` must not be *behind* the current
    lap; being level with it (the final lap) is valid.
    """
    laps_total_ok = (
        bool(is_race_session)
        and isinstance(lap, (int, float))
        and isinstance(laps_total, (int, float))
        and 0 < laps_total < 3000
        and laps_total >= lap)
    is_time_race = bool(
        is_race_session
        and not laps_total_ok
        and isinstance(time_remaining, (int, float))
        and 0 <= time_remaining < 100000)
    legacy_laps_remaining = (
        max(0, int(laps_total - lap)) if laps_total_ok else None)
    return laps_total_ok, is_time_race, legacy_laps_remaining


def derive_race_plan(is_race_session, active_session_detail, laps_total, time_remaining):
    """Return the session format without waiting for a live green-flag clock.

    SessionInfo's SessionTime is authoritative as soon as SessionNum changes.
    During formation iRacing can temporarily withhold SessionTimeRemain; that
    must not turn a known timed race into an unknown format.  Fuel/finish
    authority remains separately gated by classify_race_clock.
    """
    detail = active_session_detail if isinstance(active_session_detail, dict) else {}
    duration_s = session_time_to_seconds(detail.get('session_time'))
    laps_total_ok, live_timed, _ = classify_race_clock(
        is_race_session, 0, laps_total, time_remaining)
    if bool(is_race_session) and (duration_s is not None or live_timed):
        return {'kind': 'timed', 'configured_duration_s': duration_s}
    if laps_total_ok:
        return {'kind': 'laps', 'configured_duration_s': None}
    return {'kind': 'unknown', 'configured_duration_s': duration_s}


_str_type_logged = False   # SDK型診断を1回だけ出すためのフラグ（2026-07-20）
reader = IRacingReader()
session_info_sent = False
_iracing_mem_detected = False
_iracing_telemetry_active = False

def poll_iracing():
    global session_info_sent, _lifecycle_state
    global _iracing_mem_detected, _iracing_telemetry_active
    ir_was_connected = False
    inactive_diag_at = 0.0
    last_lap_time = None
    session_best = None
    personal_best = None
    prev_current_lap = None
    player_car_idx = -1
    player_class_id = -1
    car_class_map = {}          # car_idx -> class_id
    sessions_map = {}           # SessionNum -> SessionType（現在のセッション種別判定用）
    session_details_map = {}    # SessionNum -> configured duration/lap contract
    car_relspeed_map = {}       # car_idx -> rel speed
    car_class_est_map = {}      # car_idx -> iRacingのクラス基準ラップ秒（相対秒差用）
    car_irating_map = {}        # car_idx -> iRating（危険ドライバー警告用）
    car_sr_map = {}             # car_idx -> Safety Rating値（例 2.34）
    car_number_map = {}         # car_idx -> ゼッケン（危険ドライバー警告での認識度向上用）
    car_name_map = {}           # car_idx -> roster driver name（指名ライバル照合用）
    car_class_name_map = {}     # car_idx -> クラス名（例"GTP"。マルチクラス接近警告での読み上げ用）
    ahead_armed = {}            # car_idx -> bool（前方の危険ドライバー警告・再武装フラグ）
    danger_warned = {}          # car_idx -> last warned time（前後共通クールダウン）
    danger_ever_warned = set()  # car_idx -> このセッションで既に警告済みか（同じ危険ドライバーへの連呼を根絶。ギャップ往復での再発火を防ぐため再武装方式でなく永久に1回のみ）
    player_rel_speed = 0
    is_race_session = False
    inactive_since = None
    # ★2026-07-26 Unit E0：Driver Handoff/Inactive Driver 状態管理。
    #   純粋関数 driver_activity_mod.evaluate_driver_activity() の呼び出し用ローカル状態。
    #   session_scoped_reset にも登録し SessionNum/sig 両経路でリセットする。
    _driver_activity_local = driver_activity_mod.ACTIVE
    _driver_activity_handoff_start = None
    _force_driver_activity_broadcast = False
    # ★v3 Codex P0-4：summary pending 状態。_publish_or_stage() が dispatch 失敗した場合、
    #   payload をここに保持し、通常ポーリング位置で毎フレーム再試行する。
    #   trigger 条件が満たされた瞬間だけでなく、以降のフレームでも送信可能に。
    #   SessionNum 変更で破棄（次セッションへ持ち越さない）。summary_sent=True 後は None。
    _pending_summary = None
    _pending_non_race_summary = None
    _pending_checker_notice = None
    # ★2026-08-30 修正2：黄旗を反射イベントとして持つ。今までコース上の
    #   イエローは一度も無線になっておらず、停止車両との到着順も比較できなかった。
    #   立ち上がり（green -> caution）でだけ発火し、時刻を必ず記録する。
    yellow_flag_active = False
    yellow_flag_timestamp = None
    multiclass_warned = {}      # car_idx -> last warned time (5s stage)
    multiclass_2s_warned = {}   # car_idx -> last warned time (2s stage)
    multiclass_armed = {}       # car_idx -> bool（6秒より離れたら再武装。張り付き連呼防止）
    _gap_radio_budget.ensure_scope(None)
    _mc_approach_latch.ensure_scope(None)
    _mc_delivery_context.clear()
    multiclass_stage = _mc_approach_latch.stages  # (class,target) -> delivered approach stage
    multiclass_closing_at = {}  # car_idx -> 最後に接近を確認した時刻（待たされた接近通知の再確認用）
    multiclass_gap_history = {} # (car_idx, 秒差の出所) -> (後方gap秒, wall time)。連続縮小した車だけ接近扱い
    last_mc_diag_ts = 0.0       # マルチクラス「コールゼロ」診断ログの最終出力時刻
    battle_warned = {}          # car_idx -> last warned time
    last_battle_global = 0.0    # 全車共通のバトルコール間隔（連鎖スパム防止）
    behind_armed = {}           # car_idx -> bool（一度離れて再接近した時だけ1回警告する再武装フラグ）
    battle_ever_warned = set()  # car_idx -> このセッションで一度でもbattle_behindを鳴らした相手か（2回目以降は"再接近"の言い方にする）
    prev_session_state = 0      # previous SessionState value
    race_start_time = None      # wall time when Racing state began
    rolling_gap_warned_time = 0 # last rolling-start gap call time
    gap_call_policy = gap_call_policy_mod.GapCallPolicy()
    _pace_anchor_state = None
    last_telem_ts = 0.0         # ライブテレメトリ・スナップショットの最終送信時刻
    # Build 244 startup authority.  These values exist before the first lap and
    # are reset at every session boundary; telemetry_live may run immediately.
    _is_time_race = False
    _legacy_laps_remaining = None
    _timed_final_eval = {'reason': 'awaiting_completed_lap'}
    _milestone_laps = None
    _lap_finish_eval = None          # 周回レース：自車S/F通過時に評価した自車finish（首位による短縮）
    _lap_finish_upper = None
    # A fresh timed model is evaluated at completed laps.  Keep its checker
    # clock only long enough to bridge a real pit transition; never retain it
    # across a session and never use it to auto-announce Final Lap.
    _last_valid_timed_finish = None
    nearest_ahead_gap = None    # 直前の車とのギャップ（秒）
    nearest_behind_gap = None   # 直後の車とのギャップ（秒）
    car_pos_hist = {}           # car_idx -> (LapDistPct, timestamp)（停止車両検知用）
    car_stopped_since = {}      # car_idx -> 停止し始めた時刻（動いていればキー無し）
    stopped_check_ts = 0.0      # 停止判定の最終サンプリング時刻
    stopped_armed = {}          # car_idx -> bool（7秒圏外まで離れたら再武装）
    stopped_warned = {}         # car_idx -> last warned time
    catchup_stage = {}          # car_idx -> 前方車両への段階的キャッチアップコール、直近で知らせた段階(0=未・1=10秒・2=7秒・3=3秒)
    defend_stage = {}           # car_idx -> 後方車両への段階的ディフェンスコール、同上
    judge_llm_call_times = []   # judge_call(間引き対象kind)がLLMへ問い合わせた直近の時刻（JUDGE_LLM_BUDGET_MAX判定用）
    judge_llm_skip_log_last = {}  # kind -> 最後にcandidate-skipログを出した時刻（毎ポーリング連呼の抑止）
    gap_pace_hist = {}          # car_idx -> 直前ラップでのpace_diff（トレンド判定・確度の高低に使う）
    dir_fix_seen = {}           # car_idx -> 直近ログ済みの前後食い違い状態（DIR FIX診断のログ肥大を防ぐ間引き用）
    in_corner = False           # コーナー単位サイドバイサイド検知：今コーナー中か
    corner_over_count = 0       # 舵角がCORNER_ENTRY_RADを超えた連続サンプル数
    corner_under_count = 0      # 舵角がCORNER_EXIT_RADを下回った連続サンプル数
    corner_sides_announced = set()  # 今のコーナーで既に知らせた側（'left'/'right'/'both'）。コーナー(ゾーン)が変わったらリセット
    straight_sbs_warned = 0.0   # ストレートでの3台以上並走、最終通知時刻（クールダウン用）
    side_zone_active = False    # ⑤ コーナー or 強ブレーキ中の「サイドカー通知ゾーン」に今いるか（立ち上がりで再武装）
    # ★Build 266 Codex 差戻し⑥（旧 Build 265 未接続修正②）：ゾーン単位の dedup だけだと、
    #   同じ相手と長い接近戦（複数コーナー・ブレーキゾーンをまたぐ）で side_by_side が
    #   ゾーンが変わるたびに再発火し連呼になる。相手 car_idx × side ごとのクールダウンを追加する。
    #   安全直結(P0)自体は維持しつつ、"同じ相手・同じ側"の短時間再武装だけを抑える。
    side_by_side_last_fired = {}   # {(car_idx, side): last_fired_session_time}
    SIDE_BY_SIDE_COOLDOWN_S = 6.0
    prev_limiter_on = False     # ⑥ 直前ループでピットリミッターが作動中だったか（ON→OFF検知用）
    limiter_off_announced_stop = False  # ⑥ 今回のピットストップで既に「リミッターオフ」を鳴らしたか（二重発火防止）
    # ★八木さん実走ログ 7-4（2026-08-11 18:46:51 / 18:47:00）：同一ピットアウトで
    #   「リミッターオフ」が2回鳴った。発火条件が EngineWarnings のリミッタービット
    #   ON→OFF と、ピット退出フォールバックの2経路あり、OnPitRoad が一瞬 True へ
    #   ちらつくと再武装されて二度目が通ってしまう。
    #   指示書のとおり OnPitRoad の true→false を **一意の** 発火条件にする。
    #   再武装は「確定したピット訪問」＝ピットロード上に一定時間いたことを確認して
    #   から行う。1フレームのちらつきでは再武装しない。
    _onpit_dwell_s = 0.0
    _limiter_cycle_armed = False
    #   しきい値は「ちらつき」と「本物のピット訪問」を分ける値にする。
    #   最短のドライブスルーでもピットロード上に数秒はいるので 3 秒で足りる。
    #   1 秒では、実走で観測された1フレームのちらつきを弾けなかった（再生で確認）。
    LIMITER_OFF_MIN_PIT_DWELL_S = 3.0
    # セッションサマリー蓄積
    session_laps = []           # [{lap, time, sectors, class_pos, incident_delta}]
    session_incidents_total = 0
    session_track = ''
    session_car_class = ''
    session_car_model = ''
    session_event_type = ''
    session_num_in_class = 0
    # ★スライス1（2026-08-25）：記憶→戦略の identity と欠落フィールド。
    #   どれも Bridge が既に計算している値で、session_summary へ渡していなかっただけ。
    session_setup_fingerprint = ''   # SessionInfo 由来・同一setupの前後比較キー
    session_series_id = None         # 同一シリーズ判定キー
    race_start_class_pos = None      # ★スタート順位。捕捉できるのは Racing 遷移の一度だけ
    active_decision_id = None        # ★スライス2：提案→pit exit→blend→終了 を貫く結合キー
    # ★2026-09-17 MD#9再々差戻し：初期値も_session_scoped_reset_values()と同じ発行元から
    #   取る（起動直後、まだ一度もリセットが走っていない間のフォールバック）。
    race_instance_fallback_id = _session_scoped_reset_values()['race_instance_fallback_id']
    # ★WO-002：resolve_race_instance_id(info, ...) はセッション情報を初めて受信する
    #   前のframeでも呼ばれ得る（権威snapshotの毎frame組み立て）。yaml未着でも
    #   NameErrorにしない安全な初期値。session_infoを一度受け取れば通常のdict内容へ
    #   置き換わる（既存のinfo代入経路は不変）。
    info = {}
    # ★WO-002：Bridge内で正常受理したpoll frameの単調増加連番。プロセス内で
    #   一貫して増え続ける——reconnect・session/race変更だけでは0へ戻さない
    #   （復元・永続化はWO-009/010の範囲）。
    _source_frame_sequence = 0
    # ★WO-002：直近poll iterationで組み立てた権威snapshot（読取専用）。
    #   consumerは中身を書き換えず、必要ならcopyしてprojectionを作る。
    _race_facts_snapshot = None
    # ★WO-002：確定したOnPitRoad true->false pit exitの回数。race_instance_id／
    #   SessionNum変更でだけ0へ戻る（reset_pit_sequence_if_identity_changed、
    #   毎poll iterationで前frameの値と比較）。
    driver_pit_sequence = 0
    _pit_seq_prev_race_instance_id = None
    _pit_seq_prev_session_num = None
    # ★WO-003：immutable DriverPitEventの正本store（pit_event_id -> DriverPitEvent）。
    #   実際のrace_instance_id/session_num変更でだけresetする（driver_pit_sequenceと
    #   同じ識別、同じ場所で）。reconnectだけでは失われない。
    _driver_pit_event_store = {}
    # ★WO-003：pit entry〜exitの訪問中だけ生存する作業状態。entry検出で作り、
    #   exit確定でfinalize_driver_pit_event()へ渡した後にNoneへ戻す。
    _pit_visit_entry_fact = None
    _pit_visit_plan_reference = None
    _pit_visit_penalty_state = None
    _pit_visit_entry_race_instance_id = None
    _pit_visit_entry_session_num = None
    # ★WO-005：Plan phaseの唯一のcanonical owner。race_instance_id/session_numが
    #   実際に変わったframeでだけ`close_scope()`後に新規生成する
    #   （`_race_identity_changed_this_frame`、driver_pit_sequenceと同じ識別）。
    #   `active_decision_id`/`active_decision_plan`/`pending_strategy_proposal`は
    #   これのread-only projectionであり、以後この変数以外へ直接代入しない。
    _race_strategy_state = None
    _plan_scope_close_applied = None
    _box_delivery_ledger = box_authority_delivery_mod.new_ledger()
    _reference_dispatch_attempts = {}
    _reference_request_receipts = {}
    _plan_collision_scope = None  # race/session/failed authoritative pit sequence
    _plan_closed_identity = None  # WO-007: only genuine identity change opens a scope
    _driver_plan_command_ledger = driver_plan_command_mod.new_ledger()
    _declared_early_pit = None  # WO-019: last applied Driver early-pit declaration
    _recovery_store=recovery_mod.Store(RECOVERY_PATH)
    _recovery_scope=None
    _recovery_status='restore_pending'
    _recovery_error=_recovery_store.error
    _recovery_loaded_scope=None
    _recovery_restore_consumed=False
    _recovery_last_observed_time=None
    _recovery_gap_held_ids=set()
    _recovery_in_gap=False
    _recovery_archives={}
    _recovery_scope_archives={}
    _recovery_origins={'records':{},'events':{},'origin_epoch':canonical_mod.PROCESS_EPOCH}
    _recovery_restored=False
    _recovery_gap=False
    _recovery_constraint=None
    _recovery_constraint_record=None
    _recovery_checkpoint_id=None
    _recovery_last_save_time=None
    _recovery_fingerprint=None
    _recovery_committed=True
    active_decision_plan = None      # 同上。提案時点の Plan 根拠（採点の相手）
    # ★2026-09-16 Codex MD#4差戻し（P1-2）：B/Cは合意されるまでactive_decision_id/planへ
    #   昇格しない。Driver応答待ちの間、この提案自体をここへ保持する（Aは変更を伴わない
    #   既定Planなので合意往復を要さず、従来どおり即座にactive_decision_planへ昇格する）。
    pending_strategy_proposal = None
    strategy_options_proposal_sent = False
    # ★2026-09-17 Codex MD#8差戻し（P1）：配送のライフサイクルを明示する。
    #   None（提案なし）→'inflight'（WSへdispatchしただけ）→'audible'（Desktopが
    #   実際に発話できたとackした）。dispatchだけで「提示済み」にしない。
    strategy_proposal_delivery_state = None
    strategy_proposal_dispatch_seq = 0
    # ★2026-09-16 Codex MD#5差戻し（P1）：拒否された提案のactionable signature
    # （Plan・対象周・給油量）を覚え、条件が変わらないまま毎frame再提案しない。
    declined_plan_signatures = []
    last_weather = None              # 直近の実測天候。summary へ「その日の条件」として残す
    session_effective_fuel_capacity_l = None
    pit_enter_time = None   # ピットレーン進入時のSessionTime（所要時間実測用）
    pit_enter_lap = None    # Plan A/Bの目標周回と実行周回を照合
    pit_enter_pos = None    # 進入時のクラス順位（復帰順位の比較用）
    pit_exit_lap = None     # 退出時のLap。次のS/F通過までout_lapを保持する
    pit_enter_pct = None
    pit_enter_fuel = None
    pit_repair_start_s = 0.0
    pit_stall_start_time = None
    pit_stall_total_s = 0.0
    pit_loss_calibrator = pit_loss_calibrator_mod.PitLossCalibrator(PIT_LOSS_PATH)
    pit_service_flags_seen = None   # 316：停止中に見えたPitSvFlagsの和
    _pit_visit_black_flag = None
    # U1：全車snapshot記録。保存先は Desktop が環境変数で渡す（無ければ永続フォルダ配下 field_logs）。
    #   PITWALL_FIELD_LOG=0 で無効化できる。生成に失敗しても安全コールの経路には影響しない（None のまま走る）。
    field_pipeline = None
    field_stat_log_at = 0.0
    field_files_logged = 0
    rel_gap_log_at = 0.0
    gap_check_sent_at = 0.0   # 316：実機照合の比較表示の送信時刻
    field_roster = field_snapshot_mod.RosterTracker(log=log)   # 名簿・race id・SessionNum印・更新番号を同じ解析1回分として持つ
    try:
        if os.environ.get('PITWALL_FIELD_LOG', '1') != '0':
            _field_dir = os.environ.get('PITWALL_FIELD_LOG_DIR') or os.path.join(_config_dir, 'field_logs')
            _field_stamp = os.environ.get('PITWALL_FIELD_LOG_STAMP') or datetime.now().strftime('%Y%m%d-%H%M%S')
            field_pipeline = field_snapshot_mod.FieldPipeline(
                field_snapshot_mod.FieldRecorder(_field_dir, _field_stamp),
                on_declared=lambda _d: log("SDK TYPE DIAG(field): " + ", ".join("%s=type%s/count%s" % (_k, _v[0], _v[1]) for _k, _v in sorted(_d.items())) + " (types: 1=bool 2=int 3=bitField 4=float 5=double)"))
            globals()['_FIELD_PIPELINE_LAST'] = field_pipeline   # テスト/診断用の参照（終了時のflush用）
            log("FIELD LOG: dir=%s stamp=%s" % (_field_dir, _field_stamp))
    except Exception as _field_err:
        field_pipeline = None
        log("FIELD LOG: disabled (%s)" % repr(_field_err)[:120])
    pit_exit_forecast_shadow = None
    pit_exit_forecast_live = None
    pit_exit_forecast_live_at = None
    pit_cycle_tracker = pit_cycle_tracker_mod.PitCycleTracker()
    last_pit_cycle_outcome = None
    last_pit_service = None  # latest exact IN-limit-line -> OUT-limit-line sample
    # Exact pit facts are owned by the Bridge and follow the race into the
    # session summary.  Debrief must never infer a pit lap from Plan A/B.
    pit_events = []
    gap_authority_records = {}   # ★G1：前後GAPの権威レコード（世代判定に使う）
    strategy_plan = None     # owned plan: changes only when its truth signature changes
    strategy_plan_signature = None
    strategy_plan_revision = 0
    strategy_options = None  # fuel成立時に一度だけ固定するPlan A/B
    strategy_options_dispatch = None
    strategy_options_decision_sent = False
    strategy_options_box_call_sent = False
    _repeat_stop_gate = (False, None)  # R-B314-4: (給油後の再停止Planを保留中, 不足を確認し始めた時刻)
    latest_endurance_plan = None
    driving_style_aggregator = driving_style_mod.DrivingStyleAggregator()
    pit_entry_announced_stop = False  # SDK接近境界で先行通知済みか（1ストップ1回）
    summary_sent = False        # チェッカー後に1回だけ送る
    checkered_pending = False   # チェッカー(全体状態)は見えたが、自分はまだ完走してない待機フラグ
    qualifying_checker_crossed = False  # 予選チェッカー後、自車がS/Fを通過した
    qualifying_outlap = None
    qualifying_prev_on_pit = None
    qualifying_result_announced_for = None  # SessionNum単位で暫定順位を1回だけ通知
    latest_qualifying_result = None
    latest_session_results = {}
    session_racing_started = False  # SessionState 4(Racing)を確認した後のみサマリー送信
    fuel_strategy_warned = False
    fuel_warning_band = None
    # 完走可能とプッシュ可能は別条件。終盤に余裕が縮んだ時、以前の
    # 「ペースを上げていい」を放置せず一度だけペースキープへ戻す。
    fuel_push_authorized = False
    fuel_margin_hold_announced = False
    FUEL_PUSH_MIN_MARGIN_L = 1.5
    # ★2026-07-21 Codex指示R1：レース終了状態機械（RACING/CHECKER_OUT/PLAYER_FINISHED/DEBRIEF）。
    #   詳細はrace_lifecycle.py参照。リーダーのチェッカーと自分の完走を区別できていなかった
    #   2026-07-21 Monza実走の誤発話（燃料警告誤爆・レース終了訂正）を受けて新設。
    race_lifecycle_fsm = race_lifecycle.RaceLifecycle()
    checker_out_notice_sent = False   # CHECKER_OUT中の一度きり通知（Codex指示§3）
    last_laps_remaining_est = None    # State5以後、残り周回推定値を増加させないためのクランプ基準
    _car_idx_lap_completed_checked = False  # CarIdxLapCompletedの実在確認（診断は1回だけ）
    last_session_num = None           # ★P0(2026-07-21 Codex再指示)：SessionNum変更検知の基準値
    final_lap_notice_sent = {5: False, 3: False, 1: False}  # ★P1：Last 5/3/1の一度きり通知
    fuel_at_lap_start = None    # 直近ラップ開始時点の燃料残量（ラップ消費量算出用）
    fuel_per_lap_hist = []      # 直近ラップ毎の消費量（外れ値を均すため直近5周の平均を使う）
    pit_this_lap = False        # この周でピットを通ったか（アウト/インラップは燃料学習から除外）
    # ★Codex限定レビュー P1(#3b)：baseline/median は「有効周」だけから作る。
    #   lap_time_hist / fuel_per_lap_hist は残り周回推定など既存の消費者が多く、
    #   絞り込むと別機能へ波及するため、Phase E 専用のクリーン周履歴を別に持つ。
    #   両者は同一の _lap_valid_clean で、同じ周に、同時に積む。
    clean_fuel_per_lap_hist = []   # 有効周のみの燃費履歴（Phase E baseline/median 用）
    clean_lap_time_hist = []       # 有効周のみのラップタイム履歴（同上）
    lap_time_hist = []          # 直近ラップタイム履歴（時間制セッションの残り周回推定に使う・瞬間値の異常値対策）
    fuel_strategy = None        # 直近算出した燃料戦略(dict)。telemetry_liveで毎回同送する
    session_check_counter = 0
    last_session_sig = None
    consecutive_slow = 0       # (旧lap_slow用・2026-07-19のタイム読み上げ再設計で未使用化)
    consistent_lap_count = 0   # (旧lap_consistent用・同上)
    pace_check_last_lap = -99  # ペース判断を最後に投げた周回（3周に1回までに制限＝連呼防止）
    pit_box_pct = None         # 自分のピットボックスのLapDistPct（初回入庫で学習・以後カウントダウンに使う）
    checker_fuel_freeze = None  # ★P0-1：チェッカー到達時点のtlemetry fuelを一度だけ freeze。session_summary生成時のみ使用、以後上書きしない
    pit_marks_called = set()   # 今回の入庫で読み上げ済みの距離マーカー
    pit_prev_dist_m = None     # 前サンプルのボックスまでの距離（閾値横断の判定用）
    track_length_m = None      # コース長(m)。ピット距離の換算用
    driver_pit_trk_pct = None  # 320：SDKのストール位置（参考。照合ログ専用）
    lap_delta_hist = []        # 直近ラップのsession_best差分履歴（AIペース判断用の生データ、直近8周）
    debug_counter = 0
    # ★Build 266 Phase E：Session Race State（bridge権威）。セッションを跨がない。
    _session_race_state = session_race_state_mod.init_state()
    # ★Build 266 Codex差戻し#1：ピット"進入時"の一点スナップショットではなく、ピット中も
    #   更新し続ける最大観測値を持つ。ボックス付近／ボックス内で接触した場合、
    #   PitOptRepairLeft は OnPitRoad が True になった"後"に初めて非ゼロになるため、
    #   進入時だけを見ていると任意修理の存在そのものを取り逃がす（Monza 20実走の形）。
    _pit_service_tracker = session_race_state_mod.init_pit_service_tracker()  # 実施/取消の判定用
    # ★Codex差戻し#2：トリガー検出とPlan再計算の実行を分離するための待ち行列。
    #   フレーム前半で積み、権威データが揃うフレーム後半で一度だけ実行する。
    _pending_recalculations = []
    _pending_recalc_baselines = {'fuel': None, 'pace': None}
    _pit_repair_opt_observed_max = None   # 今回のピット訪問中に見えた任意修理秒の最大値
    _pit_damage_s_max = None              # 同・damage_s(義務+任意)の最大値（実消費秒の算出用）
    # ★Build 266 Codex差戻し#3：燃費／ペース乖離の自動監視。episodeは「一度許容内へ戻ってから
    #   再び乖離した」場合に再武装するためのカウンタ（同一乖離での毎周再発話を防ぐ）。
    _fuel_dev_episode = 0
    _pace_dev_episode = 0
    # ★2026-07-24 tow_active 削除：towing機能廃止（Yuji方針・ドライバー自発会話に任せる）
    # ★2026-07-24 post_contact_ok：crash_check発火から5秒間の走行継続監視
    #   接触後、5秒間 Speed>30km/h(=8.33m/s) を維持できたら「アライメント影響ある？」の第二声。
    #   途中で Speed<30km/h に落ちたら停止判定＝黙る（ドライバーの決定待ち）。
    post_contact_watch_start = None   # クラッシュ検知時刻（SessionTime基準）。Noneで未監視
    post_contact_speed_ok    = True   # 監視窓中に Speed>30 を維持できてるかフラグ
    prev_damage_s = 0.0        # 前回計測のdamage_s（義務+任意修理秒）。増えたら1回だけダメージ報告
    prev_incidents = None
    _finished_summary_outbox = {}
    _current_summary_identity = None
    _race_summary_settle = {}
    _session_completed_counts = {}
    _race_summary_gate_last = None   # RACE SUMMARY GATE の直前状態（変化時だけログ）
    incident_times = []
    # ★Build 266 Phase E：damage_observation の incident_delta 計算専用。prev_incidents は
    #   同フレーム内の上のincidentブロックで先に更新されてしまうため、独立して追跡する。
    _prev_incidents_for_damage = None
    # ★Build 265 Codex 差戻し 3：クリーン周判定を bridge 側で行い、broadcast/telemetry
    #   に証拠を乗せる。renderer の Lap Readout ポリシー (`Every clean lap` /
    #   `Every 2 laps`) はこの証拠だけで判定するため、テレメトリの他フィールドから
    #   推測しない。
    _lap_start_incidents = None    # 現在の周のスタート時 incidents 数（None=未初期化）
    _lap_had_pit_road = False      # この周中に OnPitRoad=True だった (pit-in)
    _lap_had_pit_road_prev = False # 前回の周が pit road を通っていた (pit-out lap)
    _lap_had_off_track = False     # この周中に PlayerTrackSurface が off-track だった
    _clean_lap_candidate_count = 0 # セッション内で発行した「クリーン周」候補累計
    # ★Build 266 Codex 差戻し⑧：PlayerTrackSurface=0(OffTrack) の単発フレームだけで
    #   その周を永久に "not clean" 扱いにしない。実走ログでの妥当性検証が済むまでは、
    #   連続2フレーム以上 off-track を観測した時だけ確定させる(1フレームのノイズ耐性)。
    #   NotInWorld(-1) はデータ欠損として streak に影響させない。
    _off_track_sample_streak = 0
    OFF_TRACK_CONFIRM_SAMPLES = 2
    prev_driver_state = None
    leader_lap_time_hist = []       # 1位の直近ラップタイム履歴（タイムサーティン耐久の終了予測用）
    leader_last_laptime_seen = None # 同じラップタイム値を重複して履歴に積まないための直前値
    sector_bounds = []          # 例 [0.0, 0.333, 0.667]
    cur_sector = None
    sector_entry_time = None
    lap_sector_times = []
    best_sectors = []
    # Latest *measured* pit/garage tyre state.  Driver handoff can happen
    # after the car has left the box, so carry this evidence forward instead
    # of attempting to read unavailable live wear at the handoff instant.
    last_tire_report = None
    prev = {
        'pos': None, 'class_pos': None, 'fuel': None, 'lap': None,
        'lapsTot': None, 'onPit': None, 'tempLap': None,
        '_sess_t': None,   # ピット滞在時間の積算用（SessionTime の前フレーム値）
    }

    _canonical_staged = []
    _canonical_telemetry = None
    _canonical_last_facts = None
    _canonical_last_inputs = None
    _recommendation_sources = {}
    _options_projection_provenance = {}
    _last_driver_action = None
    _canonical_critical = frozenset(('initial_strategy_plans','strategy_plan_decision',
        'strategy_plan_proposal','fuel_strategy_warning','fuel_strategy_safe','fuel_margin_hold','fuel_warning'))
    def _publish_or_stage(event):
        _bind_gap_radio(event)
        nonlocal _canonical_telemetry
        event_type=event.get('type')
        if event_type=='telemetry_live':
            _canonical_telemetry=copy.deepcopy(event)
            return 'STAGED'
        if (event_type in ('session_info','driver_plan_command_ack','box_delivery_ack',
                           'strategy_decision_ack','strategy_delivery_ack','fuel_reference_ack')
                or event_type=='radio' and event.get('trigger') in _canonical_critical):
            item=copy.deepcopy(event)
            # ★WO015反例修復：driver_plan_command_ack/box_delivery_ack/
            #   strategy_decision_ack/strategy_delivery_ackはそれぞれ自分の
            #   decision_idを持つ、提案固有のreceiptである。以前はここで常に
            #   「現在active」なPlanのrecordを読んでいたため、ackの対象がまだ
            #   awaiting（提案中）や既に非activeになったrecordの時、無関係な
            #   別Planのorigin_record_refが付いていた（実探査が検出した
            #   「incidental active Plan」欠陥）。decision_idがある時は必ず
            #   そのrecord自身を引く——存在しなければorigin_record_refを
            #   省略する（fail closed、別recordを代用しない）。
            if event_type in ('driver_plan_command_ack','box_delivery_ack',
                              'strategy_decision_ack','strategy_delivery_ack','fuel_reference_ack') and event.get('decision_id'):
                record=_race_strategy_state.plan_records.get(event['decision_id']) if _race_strategy_state else None
            else:
                record=plan_lifecycle_mod.active_plan_view(_race_strategy_state) if _race_strategy_state else None
            origin=canonical_mod.record_view(record)
            if event.get('trigger')=='strategy_plan_proposal':
                origin=canonical_mod.record_view(plan_lifecycle_adapter.current_awaiting_record(_race_strategy_state))
            if origin:item['origin_record_ref']=origin['record_ref']
            _canonical_staged.append(item)
            return 'STAGED'
        dispatched=broadcast(event)
        if dispatched==BROADCAST_DISPATCHED:_commit_gap_radio_delivery(event)
        return dispatched

    def _recovery_continuity():
        return {'restored':_recovery_restored,'prior_history_available':_recovery_restored,'resume_old_plan_allowed':False,
          'pit_sequence_origin':'checkpoint_observed' if _recovery_restored else 'process_observed',
          'state_origin_epoch':canonical_mod.PROCESS_EPOCH,'recovery_status':_recovery_status,'gap_unknown':_recovery_gap,
          'checkpoint_id':_recovery_checkpoint_id,'checkpoint_revision':_recovery_store.revision or None,
          'durable_commit':_recovery_committed,'error':_recovery_error,
          'stable_scope':copy.deepcopy(_recovery_scope) if _recovery_scope and 'process_epoch' not in _recovery_scope else None,
          'custody_scope':copy.deepcopy(_recovery_scope) if _recovery_scope and 'process_epoch' in _recovery_scope else None,
          'isolated_scope_archive_count':len(_recovery_scope_archives),
          'origin_epoch':_recovery_origins['origin_epoch'] if _recovery_restored else None,
          'metrics':copy.deepcopy(_recovery_store.metrics),
          'constraint_status':'pending_fresh_supported_calculation' if _recovery_constraint is not None else None}
    def _recovery_domains(boundary):
        for rid,r in _race_strategy_state.plan_records.items():_recovery_origins['records'].setdefault(rid,{'bridge_process_epoch':canonical_mod.PROCESS_EPOCH,'revision':r.revision})
        for eid in _driver_pit_event_store:_recovery_origins['events'].setdefault(eid,canonical_mod.PROCESS_EPOCH)
        return {'state':_race_strategy_state,'pit_store':dict(_driver_pit_event_store),'pit_sequence':driver_pit_sequence,
          'closed':list(_plan_closed_identity) if _plan_closed_identity else None,'collision':list(_plan_collision_scope) if _plan_collision_scope else None,
          'constraint':canonical_mod.clean(_recovery_constraint),'commands':_driver_plan_command_ledger,'box':_box_delivery_ledger,
          'visit':{'entry':_pit_visit_entry_fact,'plan_reference':_pit_visit_plan_reference,'penalty':copy.deepcopy(_pit_visit_penalty_state),
                   'race_instance_id':_pit_visit_entry_race_instance_id,'session_num':_pit_visit_entry_session_num},
          'boundary':boundary,'origins':copy.deepcopy(_recovery_origins),'archives':dict(_recovery_archives),'scope_archives':dict(_recovery_scope_archives)}

    while True:
        # A confirmed finish is captured while telemetry is available. This
        # tiny outbox can settle/retry its frozen evidence through SDK gaps or
        # a later session; it never reads new-session numbers to fill blanks.
        for _finish_key,_finish_entry in list(_finished_summary_outbox.items()):
            if time.time()<_finish_entry['deadline']:continue
            _finish_payload=debrief_outcomes_mod.refresh(copy.deepcopy(_finish_entry['payload']),_race_strategy_state)
            if not _finish_entry.get('normal_ready'):_finish_payload['final_lap_sample_status']='bounded_incomplete'
            _,_finish_sent,_finish_result=dispatch_pending_summary(_finish_payload,False,broadcast)
            if _finish_sent:
                del _finished_summary_outbox[_finish_key]
                if _finish_key==_current_summary_identity:
                    summary_sent=True
                    _pending_summary=None
        _canonical_staged=[]
        _canonical_telemetry=None
        _map_unavailable=False
        if not reader.is_open():
            if reader.open():
                log("iRacing memory map opened (attached to iRacing)")
                _iracing_mem_detected = True
                _iracing_telemetry_active = False
                inactive_diag_at = 0.0
                _publish_or_stage({'type': 'iracing_detected', 'telemetry_active': False})
            else:
                _iracing_mem_detected = False
                _iracing_telemetry_active = False
                _map_unavailable=True

        active = False if _map_unavailable else reader.is_active()
        if not active:
            if _recovery_loaded_scope is not None:
                _recovery_gap=True
                _recovery_gap_held_ids.update(r.decision_id for r in _race_strategy_state.plan_records.values() if r.phase in plan_lifecycle_mod.NON_TERMINAL_PHASES)
                _recovery_committed=False
            if not _recovery_in_gap and _pit_visit_penalty_state is not None:
                _pit_visit_penalty_state=driver_pit_event_mod.observe_black_flag_frame(
                    _pit_visit_penalty_state,driver_pit_event_mod.reconnect_gap_black_flag_evidence())
            _recovery_in_gap=True
            _inactive_snapshot=canonical_mod.build(state=_race_strategy_state,
                facts=_canonical_last_facts,inputs=_canonical_last_inputs,pit_store=_driver_pit_event_store,
                box_ledger=_box_delivery_ledger,box_projection={},gate_reason='telemetry_unavailable',
                telemetry_available=False,on_pit_road=None,on_track=None,
                recommendations={},last_driver_action=_last_driver_action,
                scope_closed=_plan_closed_identity is not None,collision=_plan_collision_scope is not None,visit_open=_pit_visit_entry_fact is not None,continuity=_recovery_continuity(),origins=_recovery_origins)
            broadcast(_inactive_snapshot.serialize())
            _remember_canonical_publication(_inactive_snapshot.serialize())

        if active and not ir_was_connected:
            log(">>> iRacing CONNECTED - telemetry flowing")
            session_info_sent = False
            reader.var_cache.clear()
            _publish_or_stage({'type': 'iracing_connected'})
            # rendererの初期値ACTIVEを引きずらせず、このloopで評価した現状態を必ず続けて通知する。
            _force_driver_activity_broadcast = True
            ir_was_connected = True
            _iracing_telemetry_active = True
            inactive_since = None
            prev_current_lap = None   # セッション移行後の誤検知防止
            last_lap_time   = None   # 次の本当のラップを必ず報告
            # ★コース/セッションが変わったら前のベストを引きずらない。
            #   でないと前コースのベストと比較して「2周続けて遅い」等の誤爆が出る。
            session_best        = None
            personal_best       = None
            consecutive_slow    = 0
            consistent_lap_count = 0
            pace_check_last_lap = -99
            # ★2026-07-20 セッションが変わったら燃料の完走判定を白紙に戻す。
            #   実走：レース終了直後に次セッションの時計(timeRem=678.5)が入り「あと7周」と誤認し、
            #   ファイナルラップで「燃料が持たない、ピット計画を決めよう」と誤警告した。
            fuel_strategy_warned = False
            fuel_warning_band = None
            leader_lap_time_hist.clear()
            lap_delta_hist.clear()
        if active:
            _recovery_in_gap=False
            # 15秒未満のSDK瞬断から復帰した場合も内部スナップショットをActiveへ戻す。
            _iracing_telemetry_active = True
            inactive_since = None

        # 切断は15秒間ずっと非アクティブな時だけ（セッション移行・ロード中を含むブリップで初期化しない）
        if not active and ir_was_connected:
            _iracing_telemetry_active = False
            if inactive_since is None:
                inactive_since = time.time()
            elif time.time() - inactive_since >= 15.0:
                log("<<< iRacing DISCONNECTED (sustained 15s)")
                _publish_or_stage({'type': 'iracing_disconnected'})
                # ★WO-003 REVISE 1 P1-3：pit visit trackerが生存中（訪問中）に
                #   sustained reconnectが起きた場合、この通信断のgap区間は
                #   権威black_flagを一切観測できていない。entry/reconnect後の
                #   frameがどちらもknown falseでも、gap中にblack flagが出て
                #   いた可能性を否定できないため、falseへ縮退させず一度だけ
                #   unknownとして畳み込む（trueが既に確定していれば
                #   observe_black_flag_frame()がno-opにする＝penalty優先は不変）。
                if _pit_visit_penalty_state is not None and not _recovery_in_gap:
                    _pit_visit_penalty_state = driver_pit_event_mod.observe_black_flag_frame(
                        _pit_visit_penalty_state,
                        driver_pit_event_mod.reconnect_gap_black_flag_evidence())
                ir_was_connected = False
                _iracing_mem_detected = False
                _iracing_telemetry_active = False
                session_info_sent = False
                last_session_sig = None
                session_effective_fuel_capacity_l = None   # 次の接続のsession情報が届くまで、前の制限を使わない
                inactive_since = None
                # ベストタイム/セクターは保持する（週末を通して継続＝エンジニアの記憶）
                reader.close()
                time.sleep(2)
                continue
            # 15秒未満の中断：何もせず維持（記憶も接続も保つ）
            time.sleep(0.3)
            continue
        elif not active:
            # 共有メモリは見えているがStatus=0の状態を、10秒ごとに原因判定可能な形で残す。
            # 2026-07-27 八木氏Build 230ではopen後36秒間ここに留まり、従来ログでは
            # 「Waiting for iRacing」しか出ず、ロード中／SDK非Activeを区別できなかった。
            now_diag = time.time()
            if now_diag - inactive_diag_at >= 10.0:
                inactive_diag_at = now_diag
                try:
                    status_raw = reader._read_int(reader.H_STATUS)
                    _buf_off, tick = irsdk_mem.get_buf_offset(reader._ptr)
                    log("IRSDK WAIT: memory_open=1 status=%s tick=%s telemetry_active=0" %
                        (status_raw, tick))
                except Exception as diag_error:
                    log("IRSDK WAIT: memory_open=1 status=read_error telemetry_active=0 error=" +
                        str(diag_error))
            time.sleep(0.3)
            continue
        else:
            inactive_since = None

        if not active:
            time.sleep(1)
            continue

        # Send session info once per connection
        # セッション情報：初回送信＋10秒ごとに変更チェック（練習→レース移行を検知）
        session_check_counter += 1
        if not session_info_sent or session_check_counter >= 100:
            session_check_counter = 0
            _field_u0 = reader.session_info_update()      # U1：名簿の世代印（更新番号→YAML→更新番号の2回読みが一致した時だけ）
            yaml_str = reader.read_session_info()
            _field_u1 = reader.session_info_update()
            if yaml_str:
                info = parse_session_info(yaml_str)
                _authority_session_num = reader.read_int('SessionNum')
                _session_authority, sig = (
                    session_authority_mod.build_session_authority(
                        info, _authority_session_num))
                info['current_session_authority'] = _session_authority
                info['current_session_num'] = _session_authority['session_num']
                info['current_session_type'] = _session_authority['session_type']
                session_details_map = info.get('session_details') or {}
                latest_qualifying_result = info.get('qualifying_result')
                latest_session_results = info.get('session_results') or {}
                # U1：全車snapshotの名簿。この解析1回分で作り直し、どのSessionNumの名簿かを一緒に持つ。
                field_roster.set_from(info.get('drivers'), resolve_race_instance_id(info, race_instance_fallback_id), _authority_session_num,
                                      _field_u0 if _field_u0 == _field_u1 else None, 'parse')
                # ★2026-07-21 Codex指示R2「原因修正」：read-only診断。DriverInfoから解析できた人数と、
                #   実テレメトリ上に car_idx が見えている数を突き合わせる。大きく食い違えば
                #   YAML解析側（parse_session_info）の問題、一致していれば「iRatingフィルタで
                #   AI車が除外される」側の問題、と次回1回の実走ログで切り分けられる。
                try:
                    _diag_cls_pos = reader.read_int_array('CarIdxClassPosition', 64)
                    _diag_live_cars = sum(1 for v in (_diag_cls_pos or []) if v and v > 0)
                    log("SESSION INFO DIAG: parsed_drivers=%d (real_drivers filter=%d) vs live_telemetry_cars=%d"
                        % (len(info.get('drivers', [])), info.get('num_drivers', 0), _diag_live_cars))
                except Exception as _e:
                    log("SESSION INFO DIAG error: " + str(_e))
                if info.get('player_car_idx', -1) >= 0:
                    if info.get('sessions'):
                        sessions_map = info['sessions']   # {SessionNum: SessionType}
                        if info.get('track_length_m'):
                            track_length_m = info['track_length_m']
                        driver_pit_trk_pct = info.get('driver_pit_trk_pct')
                    session_track = info.get('track', '')
                    session_car_class = info.get('player_car_class', '')
                    session_car_model = info.get('player_car_model', '')
                    session_event_type = info.get('event_type', '')
                    session_num_in_class = info.get('num_drivers', 0)
                    session_setup_fingerprint = info.get('setup_fingerprint') or ''
                    session_series_id = info.get('series_id')
                    if field_pipeline is not None:
                        field_pipeline.recorder.set_identity(field_snapshot_mod.log_identity(info, BUILD_VERSION))
                    session_effective_fuel_capacity_l = session_fuel_capacity_l(info)
                    session_info_sent = True
                    # ── 本当に新しいセッションの時だけ：briefing送信＋状態リセット ──
                    if (sig != last_session_sig
                            and last_session_sig is not None
                            and sig[:2] == last_session_sig[:2]
                            and _authority_session_num == last_session_num):
                        _publish_or_stage({'type': 'session_info', 'data': info})
                        log("Session authority transition sent without duplicate reset: "
                            + str(last_session_sig) + " -> " + str(sig))
                        last_session_sig = sig
                    if sig != last_session_sig:
                        _publish_or_stage({'type': 'session_info', 'data': info})
                        log("Session info sent: " + str(info.get('event_type')) + " SOF:" + str(info.get('sof'))
                            + " class:" + str(info.get('player_car_class')) + " drivers:" + str(info.get('num_drivers'))
                            + " car:" + str(info.get('player_car_model'))
                            + " currentSession:" + str(info.get('current_session_type'))
                            + " track:" + str(info.get('track')) + " iR:" + str(info.get('player_irating'))
                            + " SR:" + str(info.get('safety_rating'))
                            + " fuelPhysicalL:" + str(info.get('physical_tank_capacity_l'))
                            + " fuelLimitRatio:" + str(info.get('session_fuel_limit_ratio'))
                            + " fuelEffectiveL:" + str(info.get('effective_fuel_capacity_l'))
                            + " series:" + str(info.get('series_id'))
                            + " season:" + str(info.get('season_id'))
                            + " week:" + str(info.get('race_week'))
                            + " fixed:" + str(info.get('is_fixed_setup')))
                        # ── 診断ログ：ゼッケンとSRの不一致調査（2026-07-14 Yuji IMSA実走）──────────
                        # #28のログSR2.23 vs 結果画面SR1.51の食い違いを次回切り分けるため、iRacingの
                        # DriverInfoが「セッション開始時点で」各車に何を報告しているかをそのまま吐く。
                        # ここの値=結果画面の最終値なら我々の紐付けバグ、違えば開始時スナップショット問題。
                        for _dd in info.get('drivers', []):
                            if _dd.get('spectator', 0) == 0 and _dd.get('irating', 0) > 0:
                                _srv = round(_dd.get('lic_sublevel', 0) / 100, 2)
                                # ★2026-09-02：この行の目的は idx / car_number / SR / iRating の
                                #   紐付けを追うことで、**実名は判定にも照合にも使っていない**。
                                #   診断ログはテスターから送られ、共有もされる。他人の実名と
                                #   レーティングを残す理由が無いので出さない（機能は不変）。
                                log("  DRIVER idx=" + str(_dd.get('car_idx')) + " #" + str(_dd.get('car_number', '?'))
                                    + " LIC=" + str(_dd.get('lic_level', '?'))
                                    + "." + str(_dd.get('lic_sublevel', '?')) + "(SR " + str(_srv) + ")"
                                    + " iR=" + str(_dd.get('irating', '?')) + " class=" + str(_dd.get('class_name', '?')))
                        last_session_sig = sig
                        race_lifecycle_fsm.reset()
                        _sig_reset = _session_scoped_reset_values()
                        multiclass_gap_history.clear()
                        checker_out_notice_sent = _sig_reset['checker_out_notice_sent']
                        last_laps_remaining_est = _sig_reset['last_laps_remaining_est']
                        final_lap_notice_sent = _sig_reset['final_lap_notice_sent']
                        _timed_final_eval = _sig_reset['_timed_final_eval']
                        _milestone_laps = _sig_reset['_milestone_laps']
                        _lap_finish_eval = _sig_reset['_lap_finish_eval']
                        _last_valid_timed_finish = _sig_reset['_last_valid_timed_finish']
                        fuel_strategy_warned = _sig_reset['fuel_strategy_warned']
                        fuel_warning_band = _sig_reset['fuel_warning_band']
                        fuel_push_authorized = False
                        fuel_margin_hold_announced = False
                        fuel_per_lap_hist = _sig_reset['fuel_per_lap_hist']
                        fuel_at_lap_start = _sig_reset['fuel_at_lap_start']
                        lap_time_hist = _sig_reset['lap_time_hist']
                        fuel_strategy = _sig_reset['fuel_strategy']
                        pit_this_lap = _sig_reset['pit_this_lap']
                        pace_check_last_lap = _sig_reset['pace_check_last_lap']
                        lap_delta_hist = _sig_reset['lap_delta_hist']
                        leader_lap_time_hist = _sig_reset['leader_lap_time_hist']
                        leader_last_laptime_seen = _sig_reset['leader_last_laptime_seen']
                        prev_session_state = _sig_reset['prev_session_state']
                        race_start_time = _sig_reset['race_start_time']
                        pit_enter_time = _sig_reset['pit_enter_time']
                        pit_enter_pos = _sig_reset['pit_enter_pos']
                        pit_exit_lap = _sig_reset['pit_exit_lap']
                        pit_entry_announced_stop = _sig_reset['pit_entry_announced_stop']
                        summary_sent = _sig_reset['summary_sent']
                        checkered_pending = _sig_reset['checkered_pending']
                        session_racing_started = _sig_reset['session_racing_started']
                        session_laps = _sig_reset['session_laps']
                        # ★WO-002：driver_pit_sequenceはここでは touch しない。この分岐は
                        #   reconnectでも(last_session_sigが強制Noneにされて)通ることがあり、
                        #   その時race_instance_idがSubSessionID等の権威で不変なら pit sequence
                        #   も維持しなければならない。resetは下の毎frame処理で「実際に
                        #   race_instance_id/session_numが変わった時」だけ行う
                        #   （reset_pit_sequence_if_identity_changed）。
                        # ★WO-003 REVISE 1 P1-2：pit_eventsも同じ理由で`_sig_reset['pit_events']`
                        #   （常に[]）を無条件採用しない。canonical storeが実identity不変なら
                        #   reconnectでも保持されているので、その時点のstoreからlegacy viewを
                        #   再構成する——同一identityのreconnectでreconnect前のpitを消さない。
                        #   実際にidentity/SessionNumが変わっていれば、下の毎frame処理
                        #   （_race_identity_changed_this_frame）がstoreとこのviewを揃えてresetする。
                        pit_events = driver_pit_event_mod.legacy_pit_events_view(
                            _driver_pit_event_store)
                        race_start_class_pos = _sig_reset['race_start_class_pos']
                        active_decision_id = _sig_reset['active_decision_id']
                        active_decision_plan = _sig_reset['active_decision_plan']
                        # ★WO-005 REVISE 1 R1：sig変更（reconnectでもlast_session_sigが強制
                        #   Noneにされて通り得る）だけでは、`pending_strategy_proposal`の
                        #   dispatch_id・`strategy_options_proposal_sent`・
                        #   `strategy_proposal_delivery_state`・`strategy_proposal_dispatch_seq`・
                        #   `declined_plan_signatures`をもう無条件で捨てない——これらは
                        #   decision ID／dispatch IDへ紐付くkeyed effectであり、race_instance_id/
                        #   session_numが実際に変わった時だけ破棄する（下の毎frame処理
                        #   `_race_identity_changed_this_frame`が唯一のowner）。同一identityの
                        #   reconnectではここで一切代入せず、reconnect前の値をそのまま維持する。
                        race_instance_fallback_id = _sig_reset['race_instance_fallback_id']
                        gap_authority_records = _sig_reset['gap_authority_records']
                        session_setup_fingerprint = _sig_reset['session_setup_fingerprint']
                        session_series_id = _sig_reset['session_series_id']
                        last_weather = _sig_reset['last_weather']
                        # ★2026-07-23 Codex再指摘 P1(2回目)：SessionNum経路と同じくsig経路でも
                        #   LLM候補予算をリセットしないと、trackやevent_typeが変わった瞬間に
                        #   前セッションの予算満杯を持ち越して最初のcallが通らない事故になる。
                        judge_llm_call_times = _sig_reset['judge_llm_call_times']
                        judge_llm_skip_log_last = _sig_reset['judge_llm_skip_log_last']
                        # ★2026-07-24 Codex P1：接触監視もsig変更で捨てる
                        post_contact_watch_start = _sig_reset['post_contact_watch_start']
                        post_contact_speed_ok = _sig_reset['post_contact_speed_ok']
                        # ★2026-07-26 Unit E0：Driver Handoff 状態もsig変更で捨てる
                        _driver_activity_local = _sig_reset['_driver_activity_local']
                        _driver_activity_handoff_start = _sig_reset['_driver_activity_handoff_start']
                        _publish_or_stage({'type': 'driver_activity', 'state': _driver_activity_local})
                        # ★v3 Codex P0-4：pending summary もsig変更で破棄
                        _pending_summary = _sig_reset['_pending_summary']
                        _pending_non_race_summary = _sig_reset['_pending_non_race_summary']
                        pit_cycle_tracker = pit_cycle_tracker_mod.PitCycleTracker()
                        last_pit_cycle_outcome = None
                        _pending_checker_notice = _sig_reset['_pending_checker_notice']
                        # ★Build 265 Codex 差戻し 3：クリーン周状態を sig 変更で捨てる。
                        _lap_start_incidents = _sig_reset['_lap_start_incidents']
                        _lap_had_pit_road = _sig_reset['_lap_had_pit_road']
                        _lap_had_pit_road_prev = _sig_reset['_lap_had_pit_road_prev']
                        _lap_had_off_track = _sig_reset['_lap_had_off_track']
                        _clean_lap_candidate_count = _sig_reset['_clean_lap_candidate_count']
                        # ★Build 266 Phase E：Session Race State も sig 変更で新規化。
                        _session_race_state = _sig_reset['_session_race_state']
                        _pit_repair_opt_observed_max = _sig_reset['_pit_repair_opt_observed_max']
                        _pit_damage_s_max = _sig_reset['_pit_damage_s_max']
                        _pit_service_tracker = _sig_reset['_pit_service_tracker']
                        _pending_recalculations = _sig_reset['_pending_recalculations']
                        _pending_recalc_baselines = _sig_reset['_pending_recalc_baselines']
                        _onpit_dwell_s = _sig_reset['_onpit_dwell_s']
                        _limiter_cycle_armed = _sig_reset['_limiter_cycle_armed']
                        clean_fuel_per_lap_hist = _sig_reset['clean_fuel_per_lap_hist']
                        clean_lap_time_hist = _sig_reset['clean_lap_time_hist']
                        _fuel_dev_episode = _sig_reset['_fuel_dev_episode']
                        _pace_dev_episode = _sig_reset['_pace_dev_episode']
                        last_tire_report = _sig_reset['last_tire_report']
                        latest_endurance_plan = None
                        checker_fuel_freeze = _sig_reset['checker_fuel_freeze']  # ★P0-1：単一の真実源から取得
                        _gate_state['pending'] = None
                        _gate_state['since'] = 0.0
                        last_session_num = _authority_session_num
                if 'drivers' in info:
                    for d in info.get('drivers', []):
                        if 'car_idx' in d and d.get('name'):
                            car_name_map[d['car_idx']] = d['name']
                        if 'car_idx' in d and 'class_id' in d:
                            car_class_map[d['car_idx']] = d['class_id']
                        if 'car_idx' in d and 'class_name' in d:
                            car_class_name_map[d['car_idx']] = d['class_name']
                        if 'car_idx' in d and 'car_number' in d:
                            car_number_map[d['car_idx']] = d['car_number']
                        if 'car_idx' in d and 'class_rel_speed' in d:
                            car_relspeed_map[d['car_idx']] = d['class_rel_speed']
                        if 'car_idx' in d and 'class_est_lap_s' in d:
                            car_class_est_map[d['car_idx']] = d['class_est_lap_s']
                        if 'car_idx' in d and 'irating' in d:
                            car_irating_map[d['car_idx']] = d['irating']
                        if 'car_idx' in d and 'lic_level' in d:
                            # LicSubLevelは100倍値（例234→2.34）。無ければ中間値扱いで警告しない。
                            sub = d.get('lic_sublevel', 300)
                            car_sr_map[d['car_idx']] = round(sub / 100, 2)
                player_car_idx = info.get('player_car_idx', -1)
                player_class_id = car_class_map.get(player_car_idx, -1)
                player_rel_speed = car_relspeed_map.get(player_car_idx, 0)
                if info.get('sectors'):
                    sector_bounds = info['sectors']
                    best_sectors = [None] * len(sector_bounds)
                    log("Track sectors detected: " + str(len(sector_bounds)))

        pos         = reader.read_int('PlayerCarPosition')
        lapTime     = reader.read_float('LapLastLapTime')
        currentLap  = reader.read_float('LapCurrentLapTime')
        fuel        = reader.read_float('FuelLevel')
        lap         = reader.read_int('Lap')
        _wo008_raw_lap = lap
        if not fixed_target_authority_mod.finite(lap):
            lap = 0
        lapsTot     = reader.read_int('SessionLapsTotal')
        if not fixed_target_authority_mod.finite(lapsTot):
            lapsTot = 0
        timeRemain  = reader.read_float('SessionTimeRemain')  # 時間制セッション用(秒)。周回制では巨大値/無関係
        # 診断（2026-07-20・1回だけ）：SessionTimeRemain の宣言型を実機で確定させる。
        #   型を見て読むよう直したが、「doubleだったはず」を推測で終わらせず実測で残す。
        global _str_type_logged
        if not _str_type_logged:
            _stinfo = reader.find_var('SessionTimeRemain')
            _lapsinfo = reader.find_var('SessionLapsRemain')
            log("SDK TYPE DIAG: SessionTimeRemain=%s (4=float,5=double) val=%s | SessionLapsRemain=%s val=%s"
                % (_stinfo[0] if _stinfo else 'n/a', timeRemain,
                   _lapsinfo[0] if _lapsinfo else 'n/a', reader.read_int('SessionLapsRemain')))
            _str_type_logged = True
        onPit       = reader.read_bool('OnPitRoad')
        onTrack     = reader.read_bool('IsOnTrack')
        onPit = onPit if isinstance(onPit,bool) else None
        onTrack = onTrack if isinstance(onTrack,bool) else None
        player_track_surface = reader.read_int('PlayerTrackSurface')
        pit_service_status = reader.read_int('PlayerCarPitSvStatus')
        incidents   = reader.read_int('PlayerCarMyIncidentCount')
        # ★Build 265 Codex 差戻し 3：クリーン周状態を毎フレーム更新。
        #   iRacing PlayerTrackSurface: 0=off_world, 1=in_pit_stall, 2=approaching_pit,
        #   3=on_track（それ以外＝off track / 芝 / グラベル）。
        if onPit:
            _lap_had_pit_road = True
        # ★Build 266 Codex 差戻し⑧：単発サンプルで確定させない。実走ログでの妥当性
        #   検証が済むまでは連続 OFF_TRACK_CONFIRM_SAMPLES フレームの確認を要求する。
        if isinstance(player_track_surface, int) and player_track_surface == -1:
            pass  # NotInWorld＝データ欠損。streak を維持も破棄もしない。
        elif isinstance(player_track_surface, int) and player_track_surface not in (1, 2, 3):
            _off_track_sample_streak += 1
            if _off_track_sample_streak >= OFF_TRACK_CONFIRM_SAMPLES:
                _lap_had_off_track = True
        elif isinstance(player_track_surface, int):
            _off_track_sample_streak = 0
        if onPit:
            pit_this_lap = True   # この周でピットを通った→燃料学習から除外（アウト/インラップ）
        cur_ss      = reader.read_int('SessionState') or 0
        class_pos   = reader.read_int('PlayerCarClassPosition') or pos

        # 現在のセッションが「レース」か毎ループ判定（予選/練習でレース用アラートを出さない）。
        # EventTypeでなく SessionNum→SessionType で現在走行中のセッション種別を引く。
        cur_snum        = reader.read_int('SessionNum')
        cur_sess_type   = sessions_map.get(cur_snum, '') if cur_snum is not None else ''
        _previous_is_race_session = is_race_session
        is_race_session = ('race' in cur_sess_type.lower())
        is_qualifying_session = ('qual' in cur_sess_type.lower())

        # ★P0（2026-07-21 Codexレビュー再指摘・再々指摘で拡張）：SessionNum変更を直接検知して
        #   race_lifecycle_fsmと燃料/ラップ計測のセッション限定状態を一括resetする。
        #   旧実装は event_type|track の"sig"が変わった時にしかresetしておらず、同じイベント内での
        #   セッション遷移（Practice→Qualify→Race、耐久のレース1→レース2等）でSessionNumだけが
        #   変わるケースを取りこぼしていた。さらに再々指摘：FSMと通知フラグしかresetしておらず、
        #   fuel_strategy_warned等の燃料状態が前セッションから持ち越されていた。
        _transition_summary = None
        _changed, _reset = maybe_reset_on_session_num_change(
            cur_snum, last_session_num, race_lifecycle_fsm)
        if _changed:
            qualifying_checker_crossed = False
            latest_qualifying_result = None
            qualifying_outlap = None
            qualifying_prev_on_pit = None
            multiclass_gap_history.clear()
            # Practice/Qualify summaryはgarageで確定しない。SessionNum変更だけを権威ある終了
            # シグナルとして、reset前の旧セッション記録を一度送る。別ドライバーへのhandoff中でも
            # セッションそのものが切り替わった事実は確定しているため、安全にsummary化できる。
            if driver_activity_mod.should_finalize_non_race_summary(
                    _changed, _previous_is_race_session, bool(session_laps),
                    session_racing_started, summary_sent):
                _old_times = [r['time'] for r in session_laps if r['time'] > 0]
                if _old_times:
                    _old_summary = {
                        'type': 'session_summary',
                        # ★WO017：このsummaryを生んだ（終わった）sessionの発生identity。
                        #   reset前の前frame値であり、到着時のDesktop現在scopeで置き換えさせない。
                        'race_instance_id': _pit_seq_prev_race_instance_id,
                        'session_num': _pit_seq_prev_session_num,
                        'bridge_process_epoch': canonical_mod.PROCESS_EPOCH,
                        'track': session_track,
                        'car_class': session_car_class,
                        'car_model': session_car_model,
                        'event_type': session_event_type,
                        'is_race': False,
                        'total_laps': len(session_laps),
                        'finish_pos': class_pos,
                        'finish_pos_confirmed': False,
                        'best_lap': round(min(_old_times), 3),
                        'worst_lap': round(max(_old_times), 3),
                        'avg_lap': round(sum(_old_times) / len(_old_times), 3),
                        'fuel_sample_basis':'pit_excluded_measured',
                        'strict_clean_laps_sampled':len(clean_fuel_per_lap_hist),
                        'strict_clean_avg_fuel_per_lap':(round(sum(clean_fuel_per_lap_hist)/len(clean_fuel_per_lap_hist),3) if clean_fuel_per_lap_hist else None),
                        'measured_laps_sampled':len(fuel_per_lap_hist),
                        'avg_fuel_per_lap': (
                            round(sum(fuel_per_lap_hist) / len(fuel_per_lap_hist), 2)
                            if fuel_per_lap_hist else None),
                        # ★2026-08-31 型①捏造：`or 0` は不明を0に化けさせる（8/31 Spielberg）。
                        'incidents': prev_incidents if isinstance(prev_incidents, int) else None,
                        'laps': list(session_laps),
                        'pit_events': list(pit_events),
                        # ★WO018：同じrace/sessionのLifecycleがPlanをどう終えたか（debriefの旧Plan失効・再計算結果）。
                        'plan_outcomes': debrief_outcomes_mod.plan_outcomes(
                            _race_strategy_state, _pit_seq_prev_race_instance_id, _pit_seq_prev_session_num),
                        # ★スライス1：同一条件の検索キーと、その日の実測条件。
                        'setup_fingerprint': session_setup_fingerprint or None,
                        'series_id': session_series_id,
                        'start_class_position': race_start_class_pos,
                        # ★スライス2：session が終わった事実も同じ判断へ追記する。
                        #   DNF・切断・途中終了でも判断材料を失わないため、完走時だけ
                        #   ではなくここでも必ず結合キーを載せる。
                        'active_decision_id': active_decision_id,
                        'active_decision_plan': active_decision_plan,
                        'weather': dict(last_weather) if isinstance(last_weather, dict) else None,
                        'pit_entry_lap': (pit_events[-1].get('entry_lap') if pit_events else None),
                        'fuel_at_pit_entry': (pit_events[-1].get('fuel_added_l') if pit_events else None),
                        # ★共用生成関数（build_summary_identity_and_freeze_fields）で
                        #   cust_id / fuel_at_finish を生成。文字列grepではなく実処理で検証可能。
                        **build_summary_identity_and_freeze_fields(info, checker_fuel_freeze),
                        **driver_activity_mod.summary_metrics(session_laps,_session_completed_counts.get((_pit_seq_prev_race_instance_id,_pit_seq_prev_session_num))),
                    }
                    _transition_summary = _old_summary
            checker_out_notice_sent = _reset['checker_out_notice_sent']
            last_laps_remaining_est = _reset['last_laps_remaining_est']
            final_lap_notice_sent = _reset['final_lap_notice_sent']
            _timed_final_eval = _reset['_timed_final_eval']
            _milestone_laps = _reset['_milestone_laps']
            _lap_finish_eval = _reset['_lap_finish_eval']
            _last_valid_timed_finish = _reset['_last_valid_timed_finish']
            fuel_strategy_warned = _reset['fuel_strategy_warned']
            fuel_warning_band = _reset['fuel_warning_band']
            fuel_push_authorized = False
            fuel_margin_hold_announced = False
            fuel_per_lap_hist = _reset['fuel_per_lap_hist']
            fuel_at_lap_start = _reset['fuel_at_lap_start']
            lap_time_hist = _reset['lap_time_hist']
            fuel_strategy = _reset['fuel_strategy']
            pit_this_lap = _reset['pit_this_lap']
            pace_check_last_lap = _reset['pace_check_last_lap']
            lap_delta_hist = _reset['lap_delta_hist']
            leader_lap_time_hist = _reset['leader_lap_time_hist']
            leader_last_laptime_seen = _reset['leader_last_laptime_seen']
            prev_session_state = _reset['prev_session_state']
            race_start_time = _reset['race_start_time']
            pit_enter_time = _reset['pit_enter_time']
            pit_enter_pos = _reset['pit_enter_pos']
            pit_exit_lap = _reset['pit_exit_lap']
            pit_entry_announced_stop = _reset['pit_entry_announced_stop']
            summary_sent = _reset['summary_sent']
            checkered_pending = _reset['checkered_pending']
            session_racing_started = _reset['session_racing_started']
            session_laps = _reset['session_laps']
            # ★WO-002：driver_pit_sequenceはここでは触らない（上のsig経路と同じ理由）。
            # ★WO-003 REVISE 1 P1-2：pit_eventsも上のsig経路と同じ理由で
            #   `_reset['pit_events']`（常に[]）を無条件採用しない。canonical
            #   storeからlegacy viewを再構成する——実際のidentity/SessionNum変更は
            #   下の毎frame処理がstoreとこのviewを揃えてresetする。
            pit_events = driver_pit_event_mod.legacy_pit_events_view(
                _driver_pit_event_store)
            race_start_class_pos = _reset['race_start_class_pos']
            active_decision_id = _reset['active_decision_id']
            active_decision_plan = _reset['active_decision_plan']
            # ★WO-005 REVISE 1 R1：この`_changed`（SessionNum変更）ブロックは、下の毎frame処理の
            #   `_race_identity_changed_this_frame`と常に同じフレームで一致して発火する
            #   （session_numそのものが権威identityの一部）——`pending_strategy_proposal`の
            #   dispatch_id・`strategy_options_proposal_sent`・`strategy_proposal_delivery_state`・
            #   `strategy_proposal_dispatch_seq`・`declined_plan_signatures`・
            #   `strategy_options_decision_sent`・`strategy_options_box_call_sent`のkeyed effect
            #   resetは、唯一のowner（`_race_identity_changed_this_frame`ブロック）へ集約し、
            #   ここでは重複して代入しない。
            race_instance_fallback_id = _reset['race_instance_fallback_id']
            gap_authority_records = _reset['gap_authority_records']
            session_setup_fingerprint = _reset['session_setup_fingerprint']
            session_series_id = _reset['session_series_id']
            last_weather = _reset['last_weather']
            judge_llm_call_times = _reset['judge_llm_call_times']
            judge_llm_skip_log_last = _reset['judge_llm_skip_log_last']
            # ★2026-07-24 Codex P1：接触監視もSessionNum変更で捨てる
            post_contact_watch_start = _reset['post_contact_watch_start']
            post_contact_speed_ok = _reset['post_contact_speed_ok']
            # ★2026-07-26 Unit E0：Driver Handoff 状態もSessionNum変更で捨てる
            _driver_activity_local = _reset['_driver_activity_local']
            _driver_activity_handoff_start = _reset['_driver_activity_handoff_start']
            _publish_or_stage({'type': 'driver_activity', 'state': _driver_activity_local})
            _force_driver_activity_broadcast = False
            pit_cycle_tracker = pit_cycle_tracker_mod.PitCycleTracker()
            last_pit_cycle_outcome = None
            strategy_plan = None
            strategy_plan_signature = None
            strategy_plan_revision = 0
            strategy_options = None
            strategy_options_dispatch = None
            # ★WO-005 REVISE 1 R1：keyed effect（decision/BOX delivery effect・proposal
            #   dispatch/delivery state・dispatch sequence・declined signature）の再設定は
            #   ここでは行わない——`_race_identity_changed_this_frame`ブロックへ集約済み
            #   （このSessionNum変更ブロックと同一フレームで必ず一致して発火する）。
            race_instance_fallback_id = uuid.uuid4().hex[:12]
            latest_endurance_plan = None
            pit_enter_lap = None
            # ★P0-1：checker_fuel_freeze も SessionNum 変更で破棄（次セッション誤認防止・単一の真実源から取得）
            checker_fuel_freeze = _reset['checker_fuel_freeze']
            # ★v3 Codex P0-4：pending summary もSessionNum変更で破棄
            _pending_summary = _reset['_pending_summary']
            _pending_non_race_summary = _reset['_pending_non_race_summary']
            _pending_checker_notice = _reset['_pending_checker_notice']
            # ★Build 265 Codex 差戻し 3：クリーン周状態も SessionNum 変更で捨てる。
            _lap_start_incidents = _reset['_lap_start_incidents']
            _lap_had_pit_road = _reset['_lap_had_pit_road']
            _lap_had_pit_road_prev = _reset['_lap_had_pit_road_prev']
            _lap_had_off_track = _reset['_lap_had_off_track']
            _clean_lap_candidate_count = _reset['_clean_lap_candidate_count']
            # ★Build 266 Phase E：Session Race State も SessionNum 変更で新規化。
            _session_race_state = _reset['_session_race_state']
            _pit_repair_opt_observed_max = _reset['_pit_repair_opt_observed_max']
            _pit_damage_s_max = _reset['_pit_damage_s_max']
            _pit_service_tracker = _reset['_pit_service_tracker']
            _pending_recalculations = _reset['_pending_recalculations']
            _pending_recalc_baselines = _reset['_pending_recalc_baselines']
            _onpit_dwell_s = _reset['_onpit_dwell_s']
            _limiter_cycle_armed = _reset['_limiter_cycle_armed']
            clean_fuel_per_lap_hist = _reset['clean_fuel_per_lap_hist']
            clean_lap_time_hist = _reset['clean_lap_time_hist']
            _fuel_dev_episode = _reset['_fuel_dev_episode']
            _pace_dev_episode = _reset['_pace_dev_episode']
            last_tire_report = _reset['last_tire_report']
            if _transition_summary is not None:
                _pending_non_race_summary = _transition_summary
                log("Non-race summary pending at SessionNum transition: %d laps"
                    % _transition_summary.get('total_laps', 0))
        if cur_snum is not None:
            last_session_num = cur_snum

        # ★WO-002：この1poll iteration分の権威snapshotを一度だけ組み立てる。
        #   SessionFlags/SessionTimeはここで1回読み、以後この frame を扱う
        #   consumer（現状はpit exitのblack flag evidence投影）はここから
        #   再読込せずに使う——同じframeの根拠であることを保証するため。
        _source_frame_sequence += 1
        _this_frame_race_instance_id = resolve_race_instance_id(info, race_instance_fallback_id)
        # ★WO-002：driver_pit_sequenceは「race_instance_id/session_numが実際に
        #   変わったか」だけを見てresetする。上の複数リセット経路の"どれが今回
        #   発火したか"には依存しない——reconnectでlast_session_sigが強制的に
        #   Noneにされてsig経路を通っても、SubSessionID等でrace_instance_idが
        #   不変なら維持する（WO-002契約：reconnectだけで0に戻さない）。
        # ★WO-003：canonical DriverPitEvent storeと進行中のvisit trackerも、
        #   driver_pit_sequenceと全く同じ条件（実際のidentity変化）だけでresetする。
        #   reconnect起因の他の汎用reset経路（_sig_reset/_reset）には依存しない。
        _race_identity_changed_this_frame = (
            _pit_seq_prev_race_instance_id is not None
            and (_this_frame_race_instance_id != _pit_seq_prev_race_instance_id
                 or cur_snum != _pit_seq_prev_session_num))
        driver_pit_sequence = race_facts_mod.reset_pit_sequence_if_identity_changed(
            driver_pit_sequence,
            race_instance_id=_this_frame_race_instance_id, session_num=cur_snum,
            prev_race_instance_id=_pit_seq_prev_race_instance_id,
            prev_session_num=_pit_seq_prev_session_num)
        _pit_seq_prev_race_instance_id = _this_frame_race_instance_id
        _pit_seq_prev_session_num = cur_snum
        if _race_identity_changed_this_frame:
            # 320 P-1：学習したボックス位置はそのレース・セッション内だけ。別セッション（別ストール）の位置で
            #   距離を読まない（12/18 Monza：練習の0.0121で決勝の秒読み、実停車は0.0278＝約90m手前を案内）。
            pit_box_pct = None
            pit_marks_called.clear()
            pit_prev_dist_m = None
            _last_driver_action=None
            _recommendation_sources={}
            _options_projection_provenance={}
            _driver_pit_event_store = {}
            # ★WO-003 REVISE 1 P1-2：storeと同じ条件でpit_events互換viewも
            #   一緒にresetする——identity変更ではstore/viewとも新scopeになる
            #   （_sig_reset/_reset経路が同じframeでstoreから再構成した古い
            #   identityのviewを、ここで確実に上書きする）。
            pit_events = []
            _pit_visit_entry_fact = None
            _pit_visit_plan_reference = None
            _pit_visit_penalty_state = None
            _pit_visit_entry_race_instance_id = None
            _pit_visit_entry_session_num = None
            # ★WO-005 REVISE 1 R1：`pending_strategy_proposal`のdispatch_id・
            #   `strategy_options_proposal_sent`・`strategy_proposal_delivery_state`・
            #   `strategy_proposal_dispatch_seq`・`declined_plan_signatures`・
            #   `strategy_options_decision_sent`・`strategy_options_box_call_sent`——
            #   現在decision IDへ紐付くkeyed effect全体——は、`_race_identity_changed_
            #   this_frame`が唯一のowner。同一identityのsig refresh/reconnect
            #   （_sig_reset/_reset経路）ではこれらへ一切触れない。実際にrace_instance_id/
            #   session_numが変わった、このframeでだけ破棄する。
            pending_strategy_proposal = None
            strategy_options_proposal_sent = False
            strategy_proposal_delivery_state = None
            strategy_proposal_dispatch_seq = 0
            declined_plan_signatures = []
            strategy_options_decision_sent = False
            strategy_options_box_call_sent = False
        # ★WO-005 §4.1：Plan phaseの唯一のcanonical owner。driver_pit_sequence/
        #   storeと全く同じ識別（実際のidentity変化）だけでscopeを切り替える。
        #   reconnectだけでは同じobjectを保持する——same-identity reconnectで
        #   awaiting/active recordとhistoryを失わない（§4.7）。
        if _race_strategy_state is None:
            _race_strategy_state = plan_lifecycle_mod.new_race_strategy_state(
                _this_frame_race_instance_id, cur_snum)
            if _race_strategy_state is None:
                log('PLAN LIFECYCLE SCOPE INIT ERROR: race_instance_id=%r session_num=%r'
                    % (_this_frame_race_instance_id, cur_snum))
        elif _race_identity_changed_this_frame:
            _race_strategy_state, _lifecycle_close_outcome = plan_lifecycle_mod.close_scope(
                _race_strategy_state, reason='race_identity_changed')
            log('PLAN LIFECYCLE SCOPE CLOSED: reason=race_identity_changed status=%s'
                % _lifecycle_close_outcome.status)
            _race_strategy_state = plan_lifecycle_mod.new_race_strategy_state(
                _this_frame_race_instance_id, cur_snum)
            if _race_strategy_state is None:
                log('PLAN LIFECYCLE SCOPE INIT ERROR: race_instance_id=%r session_num=%r'
                    % (_this_frame_race_instance_id, cur_snum))
        # WO010: raw identity fence before any Plan/pit consumer; whole decode
        # and all cross-reference validation precede this atomic owner swap.
        _gap_radio_scope=(_this_frame_race_instance_id,cur_snum,info.get('player_cust_id'),canonical_mod.PROCESS_EPOCH)
        _gap_radio_budget.ensure_scope(_gap_radio_scope)
        if _gap_radio_scope != _mc_approach_latch.scope:
            multiclass_closing_at.clear()
        _mc_approach_latch.ensure_scope(_gap_radio_scope)
        _mc_delivery_context.clear()
        _mc_observed_targets = {}
        _fresh_recovery_scope=recovery_mod.custody_scope(info,_this_frame_race_instance_id,cur_snum,canonical_mod.PROCESS_EPOCH)
        if _fresh_recovery_scope is None:
            _recovery_status='identity_unsupported';_recovery_scope=None
        elif _recovery_loaded_scope!=_fresh_recovery_scope or _recovery_status=='identity_unsupported':
            _scope_switch=_recovery_loaded_scope is not None
            if _scope_switch:
                _archive_bundle=_recovery_store.loaded
                if _archive_bundle and _archive_bundle['scope']==_recovery_loaded_scope:
                    _archive_domains=dict(_archive_bundle['decoded']);_archive_domains.pop('scope_archives')
                    _archive_key=recovery_mod.scope_archive_key(_recovery_loaded_scope,_archive_bundle['process_epoch'],_archive_bundle['revision'])
                    _recovery_scope_archives[_archive_key]={'scope':copy.deepcopy(_recovery_loaded_scope),'process_epoch':_archive_bundle['process_epoch'],'revision':_archive_bundle['revision'],'domains':_archive_domains}
                # Driver identity is part of custody even when race/session
                # SDK fields stay equal. Do not re-use another driver's state.
                _race_strategy_state=plan_lifecycle_mod.new_race_strategy_state(_this_frame_race_instance_id,cur_snum)
                _driver_pit_event_store={};driver_pit_sequence=0;pit_events=[]
                _driver_plan_command_ledger=driver_plan_command_mod.new_ledger(_this_frame_race_instance_id,cur_snum)
                _declared_early_pit=None
                _box_delivery_ledger=box_authority_delivery_mod.new_ledger()
                _plan_closed_identity=None;_plan_collision_scope=None
                _pit_visit_entry_fact=None;_pit_visit_plan_reference=None;_pit_visit_penalty_state=None
                _pit_visit_entry_race_instance_id=None;_pit_visit_entry_session_num=None
                _last_driver_action=None;prev['onPit']=None
                pending_strategy_proposal=None;strategy_options=None
                fuel_per_lap_hist=[];clean_fuel_per_lap_hist=[];clean_lap_time_hist=[]
                fuel_at_lap_start=None;last_lap_time=None;lap_time_hist=[];prev_current_lap=None
                strategy_options_proposal_sent=False;strategy_options_decision_sent=False;strategy_options_box_call_sent=False
                _recommendation_sources={};_options_projection_provenance={}
                _recovery_last_observed_time=None
                _recovery_gap_held_ids=set()
            _recovery_scope=_fresh_recovery_scope
            _recovery_loaded_scope=copy.deepcopy(_fresh_recovery_scope)
            if _recovery_store.error:
                _recovery_status='restore_failed';_recovery_error=_recovery_store.error
            elif 'process_epoch' not in _fresh_recovery_scope and not _recovery_restore_consumed and _recovery_store.loaded and _recovery_store.loaded['scope']==_fresh_recovery_scope:
                _bundle=_recovery_store.loaded;_domains=_bundle['decoded']
                _recovery_scope_archives=dict(_domains['scope_archives'])
                _old_state=_domains['state']
                _recovery_constraint_record=next((r for r in _old_state.plan_records.values() if r.phase=='active' and fixed_target_authority_mod.constraint(r)),None)
                _recovery_constraint=fixed_target_authority_mod.constraint(_recovery_constraint_record)
                # A pending Driver target outlives the invalidated old active
                # record. Repeated restarts must consume the same saved target.
                if _domains['constraint'] is not None:
                    _recovery_constraint=_domains['constraint']
                    _recovery_constraint_record=next(r for r in _old_state.plan_records.values()
                        if fixed_target_authority_mod.constraint(r)==_recovery_constraint)
                _race_strategy_state=recovery_mod.invalidate_restored(_old_state)
                _driver_pit_event_store=dict(_domains['pit_store']);driver_pit_sequence=_domains['pit_sequence']
                _plan_closed_identity=tuple(_domains['closed']) if _domains['closed'] else None
                _plan_collision_scope=tuple(_domains['collision']) if _domains['collision'] else None
                _recovery_archives=copy.copy(_domains['archives'])
                _recovery_archives[_bundle['process_epoch']]={'commands':_domains['commands'],'box':recovery_mod.restore_box(_domains['box'])}
                _driver_plan_command_ledger=driver_plan_command_mod.new_ledger(_this_frame_race_instance_id,cur_snum)
                _declared_early_pit=None
                _box_delivery_ledger=box_authority_delivery_mod.new_ledger()
                _box_delivery_ledger=dataclasses.replace(_box_delivery_ledger,sequence=_domains['box'].sequence)
                _recovery_origins=copy.deepcopy(_domains['origins'])
                _visit=_domains['visit'];_pit_visit_entry_fact=_visit['entry'];_pit_visit_plan_reference=_visit['plan_reference']
                _pit_visit_entry_race_instance_id=_visit['race_instance_id'];_pit_visit_entry_session_num=_visit['session_num']
                _pit_visit_penalty_state=_visit['penalty']
                if _pit_visit_entry_fact is not None:
                    _pit_visit_penalty_state=driver_pit_event_mod.observe_black_flag_frame(_pit_visit_penalty_state,driver_pit_event_mod.reconnect_gap_black_flag_evidence())
                    pit_enter_time=_pit_visit_entry_fact.session_time_s;pit_enter_lap=_pit_visit_entry_fact.lap
                    pit_enter_fuel=_pit_visit_entry_fact.fuel_l;pit_enter_pct=_pit_visit_entry_fact.lap_dist_pct;pit_enter_pos=_pit_visit_entry_fact.class_position
                prev['onPit']=_domains['boundary']['on_pit_road']
                if _pit_visit_entry_fact is not None:prev['onPit']=True
                _pit_seq_prev_race_instance_id=_this_frame_race_instance_id;_pit_seq_prev_session_num=cur_snum
                pit_events=driver_pit_event_mod.legacy_pit_events_view(_driver_pit_event_store)
                _recovery_restored=True;_recovery_gap=True;_recovery_status='restored'
                _recovery_checkpoint_id=_bundle['checkpoint_id']
                _recovery_last_observed_time=_domains['boundary']['session_time_s']
                log('RECOVERY RESTORED: checkpoint=%s old_plan_resume=false gap_unknown=true'%_recovery_checkpoint_id)
            else:
                _recovery_status='archive_scope' if _recovery_store.loaded else 'fresh'
                if not _recovery_restore_consumed and _recovery_store.loaded:
                    _bundle=_recovery_store.loaded;_archive_domains=dict(_bundle['decoded']);_archive_domains.pop('scope_archives')
                    _recovery_scope_archives=dict(_bundle['decoded']['scope_archives'])
                    _archive_key=recovery_mod.scope_archive_key(_bundle['scope'],_bundle['process_epoch'],_bundle['revision'])
                    _recovery_scope_archives[_archive_key]={'scope':copy.deepcopy(_bundle['scope']),'process_epoch':_bundle['process_epoch'],'revision':_bundle['revision'],'domains':_archive_domains}
                _recovery_archives={};_recovery_origins={'records':{},'events':{},'origin_epoch':canonical_mod.PROCESS_EPOCH}
                _recovery_restored=False;_recovery_gap=False;_recovery_constraint=None;_recovery_constraint_record=None
            _recovery_fingerprint=None
            _recovery_restore_consumed=True
        else:
            _recovery_scope=_fresh_recovery_scope
            if _recovery_status=='identity_unsupported':_recovery_status='restored' if _recovery_restored else 'fresh'
        # ★WO-005 §4.6/§4.7：`active_decision_id`/`active_decision_plan`/
        #   `pending_strategy_proposal`はLifecycleのread-only projectionへ
        #   統一する。汎用reset経路（_sig_reset/_reset）がこのframenの
        #   早い時点でこれらをNoneへ既に書き換えていても——同一identityの
        #   reconnectではLifecycle自体は保持されている——ここで
        #   `_race_strategy_state`（保持済みまたは新scope）から必ず
        #   再投影し、この frame の最初のconsumer（pit entry freeze等）より
        #   前に正しいcontentへ戻す。以後この2変数への直接代入は、Lifecycle
        #   遷移が成功した直後の同じ再投影パターンだけで行う——他の代入経路は
        #   作らない。
        _active_plan_record_this_frame = (
            plan_lifecycle_mod.active_plan_view(_race_strategy_state)
            if _race_strategy_state is not None else None)
        if _active_plan_record_this_frame is not None:
            active_decision_id = _active_plan_record_this_frame.decision_id
            active_decision_plan = plan_lifecycle_adapter.legacy_decision_projection(
                _active_plan_record_this_frame)
            _session_race_state = session_race_state_mod.register_active_plan(
                _session_race_state, plan_id=_active_plan_record_this_frame.selected_plan,
                plan_snapshot=plan_lifecycle_adapter.legacy_strategy_options_projection(
                    _active_plan_record_this_frame),
                snapshot_id=_active_plan_record_this_frame.evidence_snapshot_id)
        else:
            active_decision_id = None
            active_decision_plan = None
        _awaiting_plan_record_this_frame = (
            plan_lifecycle_adapter.current_awaiting_record(_race_strategy_state)
            if _race_strategy_state is not None else None)
        if _awaiting_plan_record_this_frame is not None:
            # ★WO-005 REVISE 1 R1（§4.7）：`_sig_reset`（:3634-3649）と`_reset`
            #   （:3865-3899）はどちらも`pending_strategy_proposal`の
            #   `dispatch_id`／`strategy_proposal_delivery_state`／
            #   `strategy_proposal_dispatch_seq`／`declined_plan_signatures`
            #   ／`strategy_options_decision_sent`／`strategy_options_box_
            #   call_sent`へ一切触れない——同一identityのreconnect（sig再発行・
            #   SessionNum系の汎用reset経路がこのframeで発火しても）では、
            #   これらのkeyed effectは前frameの値をそのまま持ち越す。唯一の
            #   resetはこの`elif _race_identity_changed_this_frame:`ブロック
            #   （:3972-3986）で、実際に race_instance_id/session_num が
            #   変わったframeだけが対象。よってここで読む
            #   `pending_strategy_proposal.get('dispatch_id')`は「失われた値を
            #   救出する」のではなく、reconnectで一度も破棄されていない現在値を
            #   そのまま次のcontent projectionへ引き継いでいるだけである
            #   （contentだけは毎frame Lifecycle awaiting recordから再投影し、
            #   dispatch_idはbridge-local transport stateとして別管理する）。
            #   `dispatch_id`がNoneになるのは、identity変更で本当に新しい
            #   scopeが始まった時と、プロセス起動後まだ一度もdispatchして
            #   いない最初のawaiting recordの時だけであり、どちらも次の
            #   decision-lockが新しいdispatch_idを発行して正しく再送する。
            pending_strategy_proposal = plan_lifecycle_adapter.legacy_decision_projection(
                _awaiting_plan_record_this_frame,
                dispatch_id=(pending_strategy_proposal.get('dispatch_id')
                             if isinstance(pending_strategy_proposal, dict)
                             and pending_strategy_proposal.get('decision_id')==_awaiting_plan_record_this_frame.decision_id else None))
        else:
            pending_strategy_proposal = None
        _race_facts_snapshot = race_facts_mod.build_snapshot(
            race_instance_id=_this_frame_race_instance_id,
            session_num=cur_snum,
            source_frame_sequence=_source_frame_sequence,
            session_time_s=reader.read_double('SessionTime'),
            raw_session_flags=reader.read_int('SessionFlags'),
            driver_pit_sequence=driver_pit_sequence)
        _observed_time=_race_facts_snapshot['source_frame']['session_time_s']
        if recovery_mod.finite(_observed_time):
            if _recovery_last_observed_time is not None and _observed_time<_recovery_last_observed_time:
                _recovery_gap=True
                log('RECOVERY CONTINUITY: raw_session_time_rollback')
                _gap_record=plan_lifecycle_mod.active_plan_view(_race_strategy_state)
                if _gap_record and fixed_target_authority_mod.constraint(_gap_record):
                    _recovery_constraint_record=_gap_record;_recovery_constraint=fixed_target_authority_mod.constraint(_gap_record)
                _race_strategy_state=recovery_mod.invalidate_restored(_race_strategy_state,reason='raw_session_time_rollback')
                _declared_early_pit=None  # WO-019: continuity lost; never bind a later visit to it
                active_decision_id=None;active_decision_plan=None;pending_strategy_proposal=None
                strategy_options=None;_recommendation_sources={};clean_fuel_per_lap_hist=[]
                if _pit_visit_penalty_state is not None:
                    _pit_visit_penalty_state=driver_pit_event_mod.observe_black_flag_frame(_pit_visit_penalty_state,driver_pit_event_mod.reconnect_gap_black_flag_evidence())
            _recovery_last_observed_time=_observed_time
        # WO-007: freeze entry BEFORE any command, then stage commands until
        # actual exit and finish close. Intermediate consumers are held.
        _staged_driver_plan_commands = _consume_driver_plan_commands()
        _pit_exit_finalized_this_frame = False
        _frame_entry_plan = copy.deepcopy(active_decision_plan)
        # WO-019: a Driver "pit this lap" applied on an earlier frame left no active Plan.
        # The visit it announced still belongs to the Plan it invalidated (same as when the
        # declaration lands on the entry frame itself), so entry freezes that record.
        _declared_early_pit_record = early_pit_declaration_outstanding(
            _declared_early_pit, state=_race_strategy_state,
            race_instance_id=_this_frame_race_instance_id, session_num=cur_snum,
            driver_pit_sequence=driver_pit_sequence, current_lap=lap)
        if _frame_entry_plan is None and _declared_early_pit_record is not None:
            _frame_entry_plan = plan_lifecycle_adapter.legacy_decision_projection(
                _declared_early_pit_record)
        _plan_identity = (_this_frame_race_instance_id, cur_snum)
        if _race_identity_changed_this_frame:
            _plan_closed_identity = None
            _plan_collision_scope = None
        _plan_exit_pending = prev['onPit'] is True and onPit is False and onTrack is True
        _plan_gate_reason = (
            _recovery_error if _recovery_error else
            'identity_unsupported' if _recovery_status=='identity_unsupported' else
            'sdk_gap_execution_unverified' if active_decision_id in _recovery_gap_held_ids else
            'restart_constraint_pending' if _recovery_constraint is not None else
            'scope_closed' if _plan_closed_identity == _plan_identity else
            'pit_event_collision' if _plan_collision_scope and _plan_collision_scope[:2] == _plan_identity else
            'black_flag_' + _race_facts_snapshot['black_flag']['state']
            if _race_facts_snapshot['black_flag']['state'] != 'false' else
            'raw_pit_unavailable' if onPit is None else
            'raw_track_unavailable' if onTrack is None else
            'visit_open' if onPit is True or _pit_visit_entry_fact is not None else
            'pit_exit_pending' if _plan_exit_pending else
            'command_pending' if _staged_driver_plan_commands else
            'driver_early_pit_declared' if _declared_early_pit_record is not None else None)
        if _plan_gate_reason:
            log('PLAN EXECUTION HOLD: frame=%s identity=%s reason=%s'
                % (_source_frame_sequence, _plan_identity, _plan_gate_reason))
        _driver_target_constraint = fixed_target_authority_mod.constraint(
            plan_lifecycle_mod.active_plan_view(_race_strategy_state))
        # ★WO-003：訪問中(entry〜exit)の各dwell frameの権威black_flagを畳み込む。
        #   entry frame自身の初回畳み込みはpit entryブロックが行い（この時点では
        #   まだ_pit_visit_penalty_stateが未初期化のためここではスキップされる）、
        #   exit frame自身の畳み込みはpit exitブロックが明示的に行う——ここは
        #   その間の中間frameだけを拾う。
        if onPit and _pit_visit_penalty_state is not None:
            _pit_visit_penalty_state = driver_pit_event_mod.observe_black_flag_frame(
                _pit_visit_penalty_state, _race_facts_snapshot['black_flag'])

        # Always classify the current session before any first-frame snapshot.
        # Do not put this inside lap_time_changed: telemetry_live is emitted
        # immediately after connection, before a lap can possibly complete.
        _laps_total_ok, _is_time_race, _legacy_laps_remaining = classify_race_clock(
            is_race_session, lap, lapsTot, timeRemain)
        _active_session_detail = session_details_map.get(cur_snum, {})
        _race_plan = derive_race_plan(
            is_race_session, _active_session_detail, lapsTot, timeRemain)
        _configured_duration_s = _race_plan['configured_duration_s']
        if not _is_time_race:
            _timed_final_eval = {'reason': 'not_time_race'}
            # B314：走行中の周を含む自車の残り通過回数（燃料・節目発話・BOX・Desktopが同じ値を読む）。
            _milestone_laps, _lap_finish_upper = final_lap.lap_race_crossings_now(
                _lap_finish_eval, max(1, int(lap)) if isinstance(lap, (int, float)) else None,
                lapsTot) if _laps_total_ok else (None, None)

        # SessionState: 3=ParadeLaps(formation/rolling), 4=Racing
        if cur_ss == 4 and prev_session_state != 4:
            race_start_time = time.time()
            # ★スタート順位はこの瞬間にしか取れない。後から再構成できないので取りこぼさない。
            if race_start_class_pos is None and isinstance(class_pos, int) and class_pos > 0:
                race_start_class_pos = class_pos
                log('RACE START POSITION: class_pos=%d' % class_pos)
        if cur_ss >= 2:  # Warmup以上 = 何らかのセッションで走行中
            if onTrack:
                session_racing_started = True
        prev_session_state = cur_ss
        in_formation  = (cur_ss == 3)   # ローリング中 = ギャップコール停止
        # スタート直後の密集でバトルコールが暴発するのを抑制。
        # 30秒＋「1周目まるごと」＝ロングコース(ニュル等・1周7-8分)でも密集が解けるまで黙る。
        in_start_rush = (cur_ss == 4 and (
                            (race_start_time is not None and time.time() - race_start_time < 30)
                            or (lap is not None and lap <= 1)))

        # ── ドライバーの現在地（走行中/ピット/ガレージ）──
        if onPit:
            driver_state = 'pit'
        elif onTrack:
            driver_state = 'track'
        else:
            driver_state = 'garage'

        # ★2026-07-21 Codex指示R1：レース終了状態機械を毎フレーム更新する。
        #   CarIdxLapCompletedは実在未確認の変数のため、find_varで存在を確認できた時だけ使う
        #   （「存在を記憶で断定しない」Codex指示）。1回だけ結果をログに残す。
        if not _car_idx_lap_completed_checked:
            _clc_info = reader.find_var('CarIdxLapCompleted')
            log("SDK VAR CHECK: CarIdxLapCompleted " + ("exists" if _clc_info else "NOT FOUND") +
                " (race_lifecycleの補助判定はNoneのまま安全にフォールバックする)")
            _car_idx_lap_completed_checked = True
        _car_idx_lap_completed = None
        _clc_arr = None
        try:
            _clc_arr = reader.read_int_array('CarIdxLapCompleted', 64)
            if _clc_arr and 0 <= player_car_idx < len(_clc_arr):
                _car_idx_lap_completed = _clc_arr[player_car_idx]
        except Exception:
            pass
        if type(_car_idx_lap_completed) is int and _car_idx_lap_completed>=0:
            _session_completed_counts[(_this_frame_race_instance_id,cur_snum)]=_car_idx_lap_completed
            if len(_session_completed_counts)>4:_session_completed_counts.pop(next(iter(_session_completed_counts)))
        _current_summary_identity=(_this_frame_race_instance_id,cur_snum,info.get('player_cust_id'))
        _previous_lifecycle_state = race_lifecycle_fsm.state
        lifecycle_state = race_lifecycle_fsm.update(
            session_state=cur_ss, lap_last_lap_time=lapTime, telemetry_active=active,
            driver_state=driver_state, car_idx_lap_completed=_car_idx_lap_completed)
        if (is_race_session and lifecycle_state in (
                race_lifecycle.PLAYER_FINISHED, race_lifecycle.DEBRIEF)):
            _plan_closed_identity = _plan_identity
            _plan_gate_reason = 'scope_closed'
        _lifecycle_state = lifecycle_state  # ★P0：director_gate（module-level）から参照できるようにする
        # ★P0-1：プレイヤー完走時にチェッカー時点の fuel を一度だけ freeze（純粋関数・単体テスト可能）
        _prev_checker_fuel_freeze = checker_fuel_freeze
        checker_fuel_freeze = evaluate_checker_fuel_freeze(
            _previous_lifecycle_state, lifecycle_state, checker_fuel_freeze, fuel)
        if checker_fuel_freeze != _prev_checker_fuel_freeze:
            log('CHECKER FUEL FREEZE: %.1f L' % checker_fuel_freeze if isinstance(checker_fuel_freeze, (int, float)) else 'null')
        if final_lap.should_dispatch_checker_notice(
                _previous_lifecycle_state, lifecycle_state,
                bool(final_lap_notice_sent.get(1, False)),
                bool(checker_out_notice_sent)):
            _notice_fuel = round(fuel, 1) if fuel is not None else None
            _pending_checker_notice = {
                'type': 'radio',
                'trigger': 'checker_out_notice',
                'fuel': _notice_fuel,
                'message': (
                    'Checkered flag is out. Fuel remaining '
                    + str(_notice_fuel) + '.'
                    if _notice_fuel is not None
                    else 'Checkered flag is out.'),
            }

        # ★2026-07-26 Unit E0 v2 (Codex差戻し対応)：Driver Handoff/Inactive Driver 認識。
        #   使用者本人が非搭乗中（garage 中でチームメイトが走ってる）に本人向け自動発話を
        #   抑止するため、activity を毎フレーム計算して module-level に保持する。
        #   純粋関数 driver_activity_mod.evaluate_driver_activity() が状態遷移を担当。
        try:
            _da_now_time = reader.read_double('SessionTime')
        except Exception:
            _da_now_time = None
        # ★v3 Codex P0-1：明示的「運転支援再開」CMD フラグを消費
        #   （PTT は activity 判定源にしない・観戦者会話でも押されるため）
        _manual_resume_signal = _consume_manual_resume_signal()
        _new_activity, _driver_activity_handoff_start, _da_reason = (
            driver_activity_mod.evaluate_driver_activity(
                driver_state=driver_state,
                prev_activity=_driver_activity_local,
                lifecycle_state=lifecycle_state,
                handoff_start_time_s=_driver_activity_handoff_start,
                current_time_s=_da_now_time,
                manual_resume_signal=_manual_resume_signal,
            ))
        if _new_activity != _driver_activity_local:
            _activity_before = _driver_activity_local
            log("DRIVER ACTIVITY: %s -> %s (reason=%s driver_state=%s lifecycle=%s manual_resume=%s)" % (
                _driver_activity_local, _new_activity, _da_reason,
                driver_state, lifecycle_state, _manual_resume_signal))
            _driver_activity_local = _new_activity
            # Cost Telemetry とUIが「チーム車が走行中」と「本人が搭乗中」を混同しないための
            # 非音声メタデータ。E0の権威状態をそのままrendererへ渡す。
            _publish_or_stage({'type': 'driver_activity', 'state': _driver_activity_local})
            if endurance_handoff_mod.should_emit(
                    chief_engineer_config,
                    previous_activity=_activity_before,
                    new_activity=_new_activity,
                    is_race=is_race_session):
                _handoff_packet = endurance_handoff_mod.build_packet(
                    _session_race_state, current_lap=lap,
                    class_position=class_pos,
                    # _battle_context はこのフレーム後段で構築されるため、ここでは
                    # 前フレームまでのBridge権威値（次のgap走査で更新）を使う。
                    gap_ahead_s=nearest_ahead_gap,
                    roster=chief_engineer_config.get('roster'),
                    current_index=chief_engineer_config.get('current_index', 0),
                    tire_report=last_tire_report,
                    endurance_plan=latest_endurance_plan)
                _publish_or_stage({'type': 'chief_engineer_handoff',
                           'packet': _handoff_packet})
                log('CHIEF ENGINEER HANDOFF: %s' % json.dumps(
                    _handoff_packet, ensure_ascii=False, separators=(',', ':')))
                if isinstance(_handoff_packet.get('next_driver_index'), int):
                    chief_engineer_config['current_index'] = _handoff_packet['next_driver_index']
            # 非搭乗中もチーム車テレメトリは更新されるため、各候補のarmed/stage/historyを
            # そのまま残すと、本人復帰時に「チームメイト走行中に消費した段階」を引き継ぐ。
            # ACTIVE復帰を新しい本人スティント境界として、本人向け判断状態だけを初期化する。
            if (_new_activity == driver_activity_mod.ACTIVE
                    and _activity_before != driver_activity_mod.ACTIVE):
                fuel_at_lap_start = None
                fuel_per_lap_hist = []
                fuel_strategy = None
                fuel_strategy_warned = False
                fuel_warning_band = None
                checker_out_notice_sent = False
                last_laps_remaining_est = None
                final_lap_notice_sent = {5: False, 3: False, 1: False}
                post_contact_watch_start = None
                post_contact_speed_ok = True
                multiclass_warned.clear()
                multiclass_2s_warned.clear()
                multiclass_armed.clear()
                multiclass_stage.clear()
                multiclass_gap_history.clear()
                battle_warned.clear()
                behind_armed.clear()
                battle_ever_warned.clear()
                catchup_stage.clear()
                defend_stage.clear()
                gap_pace_hist.clear()
                danger_warned.clear()
                danger_ever_warned.clear()
                ahead_armed.clear()
                stopped_armed.clear()
                stopped_warned.clear()
                log("DRIVER ACTIVITY: new active stint — driver-scoped call state reset")
        if _force_driver_activity_broadcast:
            _publish_or_stage({'type': 'driver_activity', 'state': _driver_activity_local})
            _force_driver_activity_broadcast = False
        _set_driver_activity(_driver_activity_local)

        if _pending_non_race_summary is not None:
            _non_race_result = _publish_or_stage(_pending_non_race_summary)
            if _non_race_result == BROADCAST_DISPATCHED:
                log("Non-race summary dispatched from transition pending: %d laps"
                    % _pending_non_race_summary.get('total_laps', 0))
                _pending_non_race_summary = None

        # Checker fallback is retried throughout CHECKER_OUT. E0 may reject
        # the edge frame while the user is inactive or no client is attached;
        # only a real DISPATCHED result consumes it.
        if (_pending_checker_notice is not None
                and not checker_out_notice_sent
                and lifecycle_state in (
                    race_lifecycle.CHECKER_OUT,
                    race_lifecycle.PLAYER_FINISHED)):
            _checker_result = _publish_or_stage(_pending_checker_notice)
            if _checker_result == BROADCAST_DISPATCHED:
                checker_out_notice_sent = True
                _pending_checker_notice = None
        elif lifecycle_state not in (
                race_lifecycle.CHECKER_OUT,
                race_lifecycle.PLAYER_FINISHED):
            _pending_checker_notice = None

        # ★v3 Codex P0-4：session_summary の pending 化＋通常ポーリング位置での再試行。
        #   従来は driver_state 変化ブロック内でのみ 1発 broadcast し、失敗しても再試行なし
        #   （次フレームは driver_state 変化イベントが来ないため）。
        #   ここで毎フレーム条件を判定し、pending payload を作って retry ループへ送る。

        # pending race summary を必要なら生成（同じ payload を再送するのに使う）。
        # Practice/Qualifyは上のSessionNum変更時だけ確定し、garage単独では生成しない。
        if _pending_summary is None and not summary_sent and session_laps and session_racing_started:
            _may_summary = False
            if is_race_session:
                # レース：真の完走のみ（activity=FINISHED × lifecycle=PLAYER_FINISHED）
                # lifecycle は最終S/F通過を検出したフレームで先に PLAYER_FINISHED になるが、
                # session_laps への最終ラップ追加はこの後の lap_time_changed ブロックで行われる。
                # last_lap_time が現値へ追いつく次フレームまで待ち、最終ラップ欠落を防ぐ。
                # ★2026-09-02 修正：この条件は **完走時に永遠に開かない**。
                #   `session_laps[-1]['lap']` は完了した周、`lap` は走行中の周であり、
                #   完走の瞬間は前者=12／後者=13 のように必ず1ずれる。
                #   走行中の周はレース終了により完了しないので、等号は成立しない。
                #   Build 293 で入れた RACE SUMMARY GATE が 9/2 Le Mans 実走で
                #   35サンプル出力し `may=True` 0回、`RACE RESULT` 0件を実測した
                #   （8/30・8/31朝・8/31夜・9/2 の4走行すべて同じ）。
                #   本来の意図は「最終ラップが session_laps へ入るまで待つ」であり、
                #   完走時は **直前に完了した周** が入っていれば足りる。
                _last_rec = session_laps[-1] if session_laps else None
                _rec_lap = _last_rec.get('lap') if _last_rec else None
                _latest_lap_recorded = bool(
                    _last_rec is not None
                    and isinstance(_rec_lap, int)
                    # 走行中の周そのもの（周回中に確定した場合）か、その直前の周
                    # （完走で走行中の周が完了しない場合）のどちらかが入っていればよい。
                    and _rec_lap in (lap, lap - 1)
                    and _last_rec.get('time') is not None
                    and _last_rec.get('time') > 0)
                _should_fire = driver_activity_mod.should_fire_race_summary(
                    _driver_activity_local, lifecycle_state)
                _race_summary_settle,_summary_ready=driver_activity_mod.settle_finished_summary(
                    _race_summary_settle,(_this_frame_race_instance_id,cur_snum,info.get('player_cust_id')),
                    time.time(),_should_fire,lapTime,_car_idx_lap_completed,
                    _last_rec.get('completed_lap') if _last_rec else None,lap)
                _should_fire=_should_fire or 'started' in _race_summary_settle
                if 'started' in _race_summary_settle and _current_summary_identity not in _finished_summary_outbox:
                    _frozen_completed=_car_idx_lap_completed if _race_summary_settle.get('counter_consistent') else None
                    _finished_summary_outbox[_current_summary_identity]={'deadline':_race_summary_settle['started']+4,'payload':{
                      'type':'session_summary','race_instance_id':_this_frame_race_instance_id,'session_num':cur_snum,
                      'bridge_process_epoch':canonical_mod.PROCESS_EPOCH,'track':session_track,'track_display':info.get('track_display'),'car_model':session_car_model,
                      'race_format':_race_plan.get('kind'),'configured_duration_s':_configured_duration_s,
                      'total_laps_rule':lapsTot if _laps_total_ok and lapsTot and lapsTot>0 else None,
                      'car_class':session_car_class,'event_type':session_event_type,'is_race':True,
                      'finish_pos':None,'finish_pos_confirmed':False,'laps':copy.deepcopy(session_laps),
                      'incidents':prev_incidents if isinstance(prev_incidents,int) else None,
                      'pit_events':copy.deepcopy(pit_events),'weather':copy.deepcopy(last_weather),
                      'plan_outcomes':debrief_outcomes_mod.plan_outcomes(_race_strategy_state,_this_frame_race_instance_id,cur_snum),
                      'setup_fingerprint':session_setup_fingerprint or None,'series_id':session_series_id,
                      'start_class_position':race_start_class_pos,
                      'avg_fuel_per_lap':round(sum(fuel_per_lap_hist)/len(fuel_per_lap_hist),3) if fuel_per_lap_hist else None,
                      'fuel_sample_basis':'pit_excluded_measured','measured_laps_sampled':len(fuel_per_lap_hist),
                      'strict_clean_laps_sampled':len(clean_fuel_per_lap_hist),
                      'strict_clean_avg_fuel_per_lap':round(sum(clean_fuel_per_lap_hist)/len(clean_fuel_per_lap_hist),3) if clean_fuel_per_lap_hist else None,
                      **build_summary_identity_and_freeze_fields(info,checker_fuel_freeze),
                      **driver_activity_mod.summary_metrics(session_laps,_frozen_completed)}}

                if _current_summary_identity in _finished_summary_outbox:
                    _finish_evidence=_finished_summary_outbox[_current_summary_identity]['payload']
                    _finish_evidence.update(driver_activity_mod.summary_metrics(session_laps,
                        _car_idx_lap_completed if _race_summary_settle.get('counter_consistent') else None))
                    _finish_evidence.update(laps=copy.deepcopy(session_laps),last_observed_completed_laps=_car_idx_lap_completed)
                _lap_time_settled = last_lap_time == lapTime
                # tests_phase_ab_integration.py は、この式の末尾の形を契約文字列として
                # 検査し、同じ形を消す変異も見ている。式の意味は変えずに括弧を保つこと。
                _may_summary = (
                    _should_fire and _lap_time_settled and _latest_lap_recorded)
                _may_summary=_summary_ready and (_may_summary or _race_summary_settle.get('timed_out',False))
                # ★2026-09-01：実走ログ3本（8/30夕・8/31朝・8/31夜）すべてで
                #   レースsummaryが一度も発行されず、最終順位・iRating・incidentsが
                #   デブリーフへ届いていなかった。どの条件で止まったかを残す記録が
                #   1行も無く原因を特定できなかったため、状態が変わった時だけ出す。
                # ★2026-09-02 P0 修正：以前ここで `_gate_state` という名前を使っていた。
                #   これはモジュール変数（発話ゲートの保留状態・1245行）と同名で、
                #   同じ関数内で代入したことで poll_iracing() 内の全ての `_gate_state` が
                #   ローカル扱いになり、2872行の `_gate_state['pending']` が
                #   UnboundLocalError を投げて **telemetry スレッドごと落ちた**。
                #   Build 292 の実走（9/2 10:45:22）で発生。名前を専用のものへ変える。
                # Settlement can become ready without changing the three
                # original gate inputs. Record the resulting gate transition
                # as well, so a successful dispatch is visible in diagnostics.
                _rs_gate_state = (_should_fire, _lap_time_settled, _latest_lap_recorded, _may_summary)
                if _rs_gate_state != _race_summary_gate_last:
                    _race_summary_gate_last = _rs_gate_state
                    _last_row = session_laps[-1] if session_laps else {}
                    log('RACE SUMMARY GATE: may=' + str(_may_summary)
                        + ' should_fire=' + str(_should_fire)
                        + ' lap_time_settled=' + str(_lap_time_settled)
                        + '(last=' + repr(last_lap_time) + ' cur=' + repr(lapTime) + ')'
                        + ' latest_lap_recorded=' + str(_latest_lap_recorded)
                        + '(rec_lap=' + repr(_last_row.get('lap')) + ' cur_lap=' + repr(lap)
                        + ' rec_time=' + repr(_last_row.get('time')) + ')'
                        + ' activity=' + str(_driver_activity_local)
                        + ' lifecycle=' + str(lifecycle_state))
            if _may_summary:
                _times = [r['time'] for r in session_laps if r['time'] > 0]
                if _times:
                    _best_t = min(_times)
                    _worst_t = max(_times)
                    _avg_fuel_summary = (
                        round(sum(fuel_per_lap_hist) / len(fuel_per_lap_hist), 2)
                        if fuel_per_lap_hist else None)
                    if is_race_session:
                        _half = max(1, len(_times) // 2)
                        _pace_first = round(sum(_times[:_half]) / _half, 3)
                        _pace_last = round(sum(_times[_half:]) / max(1, len(_times) - _half), 3)
                    else:
                        _pace_first = _pace_last = None
                    _pending_summary = {
                        'type': 'session_summary',
                        # ★WO017：summaryを確定したframeのrace/session（送信が遅れても発生元を保つ）。
                        'race_instance_id': _this_frame_race_instance_id,
                        'session_num': cur_snum,
                        'bridge_process_epoch': canonical_mod.PROCESS_EPOCH,
                        'track': session_track,
                        'car_class': session_car_class,
                        'car_model': session_car_model,
                        'event_type': session_event_type,
                        'is_race': is_race_session,
                        'total_laps': len(session_laps),
                        'finish_pos': None,
                        # CarIdxClassPosition is still a live telemetry value here.
                        # Do not present it as an official final result until an
                        # authoritative SessionInfo result row is matched.
                        'finish_pos_confirmed': False,
                        'best_lap': round(_best_t, 3),
                        'worst_lap': round(_worst_t, 3),
                        'avg_lap': round(sum(_times) / len(_times), 3),
                        'avg_fuel_per_lap': _avg_fuel_summary,
                        'fuel_sample_basis':'pit_excluded_measured',
                        'strict_clean_laps_sampled':len(clean_fuel_per_lap_hist),
                        'strict_clean_avg_fuel_per_lap':(round(sum(clean_fuel_per_lap_hist)/len(clean_fuel_per_lap_hist),3) if clean_fuel_per_lap_hist else None),
                        'measured_laps_sampled':len(fuel_per_lap_hist),
                        'pace_first_half': _pace_first,
                        'pace_last_half': _pace_last,
                        # ★2026-08-31 型①捏造：`or 0` は **不明を0に化けさせる**。
                        #   Incidents を読めていない session でも「Incidents 0」と
                        #   断定して発話していた（8/31 Spielberg 実走）。
                        #   不明は None のまま出口まで通し、消費側で不足として扱う。
                        'incidents': prev_incidents if isinstance(prev_incidents, int) else None,
                        'laps': session_laps,
                        'pit_events': list(pit_events),
                        # ★WO018：同じrace/sessionのLifecycleがPlanをどう終えたか（debriefの旧Plan失効・再計算結果）。
                        'plan_outcomes': debrief_outcomes_mod.plan_outcomes(
                            _race_strategy_state, _this_frame_race_instance_id, cur_snum),
                        # ★スライス1：同一条件の検索キーと、その日の実測条件。
                        'setup_fingerprint': session_setup_fingerprint or None,
                        'series_id': session_series_id,
                        'start_class_position': race_start_class_pos,
                        'track_display':info.get('track_display'),
                        'race_format':_race_plan.get('kind'),'configured_duration_s':_configured_duration_s,
                        'total_laps_rule':lapsTot if _laps_total_ok and lapsTot and lapsTot>0 else None,
                        # ★スライス2：session が終わった事実も同じ判断へ追記する。
                        #   DNF・切断・途中終了でも判断材料を失わないため、完走時だけ
                        #   ではなくここでも必ず結合キーを載せる。
                        'active_decision_id': active_decision_id,
                        'active_decision_plan': active_decision_plan,
                        'weather': dict(last_weather) if isinstance(last_weather, dict) else None,
                        'pit_entry_lap': (pit_events[-1].get('entry_lap') if pit_events else None),
                        'fuel_at_pit_entry': (pit_events[-1].get('fuel_added_l') if pit_events else None),
                        # ★共用生成関数（build_summary_identity_and_freeze_fields）で
                        #   cust_id / fuel_at_finish / checker_fuel_l を生成。
                        **build_summary_identity_and_freeze_fields(info, checker_fuel_freeze),
                        **driver_activity_mod.summary_metrics(session_laps,_car_idx_lap_completed if _race_summary_settle.get('counter_consistent') else None),
                        'last_observed_completed_laps':_session_completed_counts.get((_this_frame_race_instance_id,cur_snum)),
                        'final_lap_sample_status':_race_summary_settle.get('status','unknown'),
                    }
                    _official_rows = latest_session_results.get(cur_snum, [])
                    _official_player = next((r for r in _official_rows
                                             if r.get('car_idx') == player_car_idx), None)
                    _overall_zero = any(r.get('position_zero') == 0 for r in _official_rows)
                    _class_zero = any(r.get('class_position_zero') == 0 for r in _official_rows)
                    if (_official_player and _overall_zero and _class_zero
                            and _official_player.get('class_position_zero', -1) >= 0):
                        _pending_summary['finish_pos'] = (
                            _official_player['class_position_zero'] + 1)
                        _pending_summary['overall_finish_pos'] = (
                            _official_player.get('position_zero', -1) + 1
                            if _official_player.get('position_zero', -1) >= 0 else None)
                        _pending_summary['finish_pos_confirmed'] = True
                        _pending_summary['finish_pos_source'] = 'ResultsPositions'
                    log('Session summary pending: %d laps, best %s (route=%s)' % (
                        len(session_laps), str(round(_best_t, 3)),
                        'race' if is_race_session else 'non_race'))

        # pending 再送ループ（毎フレーム走る・成功まで諦めない）
        if _pending_summary is not None and not summary_sent:
            # ★v3 Codex P1：DISPATCHED のみ成功。HELD/DROPPED は同じpayloadを保持。
            # ★WO018：保持中に同じrace/sessionのLifecycleが進んだ（本人完走のsession_end close等）なら
            #   送信直前の結果へ更新する。scopeが変わった後（別race/session）は作成時の値を保つ。
            _pending_summary = debrief_outcomes_mod.refresh(_pending_summary, _race_strategy_state)
            if _current_summary_identity in _finished_summary_outbox:
                _finished_summary_outbox[_current_summary_identity].update(payload=copy.deepcopy(_pending_summary),normal_ready=True)
            _summary_snapshot = _pending_summary
            _pending_summary, summary_sent, _summary_result = dispatch_pending_summary(
                _pending_summary, summary_sent, broadcast)
            if _summary_result == BROADCAST_DISPATCHED:
                _finished_summary_outbox.pop((_summary_snapshot.get('race_instance_id'),_summary_snapshot.get('session_num'),_summary_snapshot.get('cust_id')),None)
                log('Session summary dispatched (from pending): %d laps' %
                    _summary_snapshot.get('total_laps', 0))
                if _summary_snapshot.get('is_race'):
                    _rr_best = _summary_snapshot.get('best_lap')
                    _rr_avg = _summary_snapshot.get('avg_lap')
                    log('===== RACE RESULT ===== '
                        + 'track=' + str(_summary_snapshot.get('track'))
                        + ' finish_pos(class)=' + str(_summary_snapshot.get('finish_pos'))
                        + ' laps=' + str(_summary_snapshot.get('total_laps'))
                        + ' best=' + str(_rr_best)
                        + ' avg=' + str(_rr_avg)
                        + ' pace_first_half=' + str(_summary_snapshot.get('pace_first_half'))
                        + ' pace_last_half=' + str(_summary_snapshot.get('pace_last_half'))
                        + ' incidents=' + str(_summary_snapshot.get('incidents'))
                        + ' ======================')
                    # ★2026-08-31：8/31 Spielberg 実走で「Incidents 0」と発話したが、
                    #   ドライバー申告は4〜5だった。`or 0` による None→0 は上で塞いだが、
                    #   **iRacing が実際に何を返していたか**はログに無く判別できない。
                    #   0 が本物の読み値なのか、変数が見つかっていないのかを次走で確定する。
                    _inc_probe = reader.find_var('PlayerCarMyIncidentCount')
                    log('INCIDENTS DIAG: summary=' + str(_summary_snapshot.get('incidents'))
                        + ' prev_incidents=' + repr(prev_incidents)
                        + ' live_read=' + repr(reader.read_int('PlayerCarMyIncidentCount'))
                        + ' var_found=' + ('yes' if _inc_probe else 'no')
                        + ' team=' + repr(reader.read_int('PlayerCarTeamIncidentCount'))
                        + ' driver=' + repr(reader.read_int('PlayerCarDriverIncidentCount')))
                checkered_pending = False

        if driver_state != prev_driver_state:
            _publish_or_stage({'type': 'driver_state', 'state': driver_state})
            # ガレージから復帰＝新しいスティント開始（耐久レースのドライバー交代・給油の可能性が高い）。
            #   古いスティントの燃料消費履歴（fuel_per_lap_hist）を持ち越すと、交代直後に「あと何周」を
            #   聞かれた時、前任ドライバーの消費率×今のスティントの残燃料で計算してしまい数字が破綻する
            #   （2026-07-11の耐久レースログで実際に発生：交代直後に燃料0/聞き返しが起きた）。
            #   ここでリセットすれば、以後はこのスティントの実測だけで再計算が始まる
            #   （clean_laps_sampledが2-3周の時点でも平均は出るので、5周貯まるのを待たず答えられる）。
            # 燃料履歴等の本人スティントresetは、上のdriver_activity ACTIVE復帰で一元実行する。
            # 単純なgarage→pitは交代先ドライバーでも観測されるため、ここではresetしない。
            # ★v3 Codex P0-2：garage 単独では Practice/Qualify の終了証拠にならない。
            #   HANDOFF/INACTIVE で summary を出さない。ここでは payload の準備のみを
            #   別ブロック（下記 session_end_confirmed 判定）に移す。
            #   ドライバー交代の garage 遷移では summary_sent は立てない。
            log('driver state -> ' + driver_state)
            prev_driver_state = driver_state

        lfTemp      = reader.read_float('LFtempCM')
        rfTemp      = reader.read_float('RFtempCM')
        lrTemp      = reader.read_float('LRtempCM')
        rrTemp      = reader.read_float('RRtempCM')

        # ── 気象データ（八木さん実走で「路面温度データ来てない」が判明→追加） ──
        # iRacing SDKは摂氏で返す。ドライバーは華氏派も多いが、まず数字を渡してAI側でどちら派にも対応。
        # None判定はvalue is not None で厳密に（0℃も有効値なので truthy判定はダメ）。
        track_temp_c = reader.read_float('TrackTempCrew')   # 路面温度（クルーが報告する路面表面温度・耐久で刻々変わる主要変数）
        if track_temp_c is None:
            track_temp_c = reader.read_float('TrackTemp')   # フォールバック（TrackTempCrewが無い/Noneのセッション用）
        air_temp_c   = reader.read_float('AirTemp')         # 気温
        rel_humidity = reader.read_float('RelativeHumidity') # 湿度 0..1
        # TrackWetness is irsdk_TrackWetness (0..7), NOT a 0..1 ratio.
        # 0=unknown, 1=dry, 2=mostly dry, 3=very lightly wet, 4=lightly wet,
        # 5=moderately wet, 6=very wet, 7=extremely wet.
        track_wet_code = reader.read_int('TrackWetness')
        if track_wet_code not in range(1, 8):
            track_wet_code = None
        weather = {
            'track_temp_c': round(track_temp_c, 1) if track_temp_c is not None else None,
            'air_temp_c':   round(air_temp_c, 1)   if air_temp_c is not None   else None,
            'humidity':     round(rel_humidity * 100, 0) if rel_humidity is not None else None,
            'track_wetness_code': track_wet_code,
        }
        last_weather = weather   # session_summary が「その日の条件」として運ぶ

        # ── コーナー単位サイドバイサイド検知（新規・2026-07-14 Yuji設計）──
        # 舵角(SteeringWheelAngle)でコーナー進入/脱出を検知し、その間だけiRacing公式スポッター値
        # (CarLeftRight)を見て「隣に車がいるか」を判定する。左右の物理位置はiRacing自身が計算済みの
        # 値をそのまま使う(自前で推定する必要なし・CarLeftRight: 0=off 1=clear 2=左 3=右 4=両側 5=左2台 6=右2台)。
        # ヒステリシスで閾値ギリギリのふらつきによる誤検知/連続発火を防ぐ(3サンプル連続で判定)。
        steering_angle = reader.read_float('SteeringWheelAngle')
        car_left_right = reader.read_int('CarLeftRight')
        brake_val = reader.read_float('Brake')
        throttle_val = reader.read_float('Throttle')

        # ── 発話「間合い」窓の判定（Version A・毎サイクル）──
        # ほぼ直進(舵角小)かつブレーキ踏んでない＝プロアクティブ無線を"開始"して良い窓。
        # 保留があれば窓が開いた瞬間に送る（flush）。安全直結はemit_radioでゲート無視。
        _steer_abs = abs(steering_angle) if steering_angle is not None else 0.0
        _brake_now = brake_val if brake_val is not None else 0.0
        _speech_controls_known = steering_angle is not None and brake_val is not None
        speak_window_ok = (
            _speech_controls_known
            and (_steer_abs < SPEAK_STEER_RAD)
            and (_brake_now < SPEAK_BRAKE_TH))
        _speech_speed = reader.read_float('Speed')
        # グリッド停止・停止中の会話をコーナー用安全窓で長時間保留しない。
        # 約18km/h未満は運転負荷が低く、通常会話を即時に返してよい。
        # Speed欠損を「停止」と解釈してfail-openしない。走行状態ならゲートを維持し、
        # 操舵/ブレーキも欠損していればwindow_ok=falseとして安全無線以外を保留する。
        _speech_gate_active = (
            driver_state == 'track'
            and (_speech_speed is None or _speech_speed >= 5.0))
        _set_speak_gate(speak_window_ok, _speech_gate_active)
        # A held GAP sentence must not be released against the previous poll's
        # adjacent-car snapshot.  The current poll refreshes that snapshot in
        # the GAP block below, then calls flush_radio().  Non-GAP radio does
        # not depend on that snapshot and can still leave immediately.
        _pending_radio = _gate_state.get('pending')
        _pending_is_gap = bool(
            isinstance(_pending_radio, dict)
            and (_pending_radio.get('trigger') == 'gap_trend' or _is_gap_information(_pending_radio)))
        if _pending_is_gap and (
                not onTrack or onPit or in_formation or is_qualifying_session):
            _invalidate_gap_live_context('gap_delivery_context_unavailable')
            flush_radio()
        elif not _pending_is_gap:
            flush_radio()
        # Start-rush suppression is for strategic/battle chatter only.  A
        # CarLeftRight safety warning is most valuable at the first corner,
        # so arm the side-by-side detector as soon as green racing begins.
        if steering_angle is not None and is_race_session and session_racing_started:
            _sa = abs(steering_angle)
            if _sa > CORNER_ENTRY_RAD:
                corner_over_count += 1
                corner_under_count = 0
            elif _sa < CORNER_EXIT_RAD:
                corner_under_count += 1
                corner_over_count = 0
            else:
                corner_over_count = 0
                corner_under_count = 0

            # ⑤ ラグ対策：進入は即(1サンプル)で確定する。追い抜きはコーナー手前から始まり、以前は
            # 「舵角が3サンプル(0.3秒)乗るまで待つ」せいで相手が1/4前に出てからのコールになっていた。
            # 脱出はヒステリシスで3サンプル継続（コーナー中の一瞬の戻し舵での誤脱出を防ぐ）。
            if not in_corner and corner_over_count >= 1:
                in_corner = True
                corner_over_count = 0
            elif in_corner and corner_under_count >= 3:
                in_corner = False
                corner_under_count = 0

            # ⑤ 「サイドカー通知ゾーン」＝コーナー中 or 強めのブレーキ中。追い抜きはブレーキング勝負で
            # 始まり、舵角が乗る前にCarLeftRight(公式スポッター)は既に隣を検知している。舵角ロックを
            # 待たずブレーキ検知で前倒しすることで「相手が並ぶ前」にコールする。ゾーン立ち上がりで再武装。
            braking = brake_val is not None and brake_val > 0.35
            in_side_zone = in_corner or braking
            if in_side_zone and not side_zone_active:
                side_zone_active = True
                corner_sides_announced = set()  # 新しいゾーン＝再武装
            elif not in_side_zone and side_zone_active:
                side_zone_active = False

            _now3 = time.time()
            if in_side_zone and car_left_right is not None and car_left_right >= 2:
                _side = {2: 'left', 5: 'left', 3: 'right', 6: 'right', 4: 'both'}.get(car_left_right)
                # ★Build 266 Codex 差戻し⑥：CarLeftRight はスカラー値で相手の car_idx を
                #   持たない。同じ相手との長い接近戦を近似するため side をキーとした
                #   クールダウンを追加する(ゾーンをまたいでも短時間の再武装を防ぐ)。
                #   安全直結(P0)自体は落とさない＝クールダウン内でも新しい side（both等）へは即時反応。
                _last_fired = side_by_side_last_fired.get(_side, 0.0)
                _cooldown_elapsed = (_now3 - _last_fired) >= SIDE_BY_SIDE_COOLDOWN_S
                if _side and _side not in corner_sides_announced and _cooldown_elapsed:
                    corner_sides_announced.add(_side)
                    side_by_side_last_fired[_side] = _now3
                    if True:  # サイドコールは安全直結＝短めのクールダウン。側ごとにdedup済み。
                        _side_msg = {'left': 'Car left.', 'right': 'Car right.', 'both': 'Cars both sides.'}[_side]
                        # CarLeftRight はスカラーで car_idx を持たない。identity は
                        # side だけ＝存在しない車番を作らない。観測時刻は必ず送る。
                        _publish_or_stage({'type': 'radio', 'trigger': 'side_by_side', 'side': _side,
                                   'source_timestamp': round(_now3, 3),
                                   'car_left_right': car_left_right,
                                   'message': _side_msg})
                        last_battle_global = _now3
            # ストレートでも、追い抜き直後の横並びは公式spotter値をそのまま一度だけ伝える。
            # ただし formation/grid の誤案内を避け、Race が実際に開始済みの場合だけに限定する。
            elif (not in_side_zone and session_racing_started
                  and car_left_right in (2, 3)):
                _side = {2: 'left', 3: 'right'}[car_left_right]
                _last_fired = side_by_side_last_fired.get(_side, 0.0)
                if _now3 - _last_fired >= SIDE_BY_SIDE_COOLDOWN_S:
                    side_by_side_last_fired[_side] = _now3
                    _side_msg = {'left': 'Car left.', 'right': 'Car right.'}[_side]
                    _publish_or_stage({'type': 'radio', 'trigger': 'side_by_side',
                               'side': _side, 'source_timestamp': round(_now3, 3),
                               'car_left_right': car_left_right,
                               'message': _side_msg})
                    last_battle_global = _now3
            # ストレート(ゾーン外)で3台以上並走の検知。CarLeftRight=4(両側)/5/6(片側2台)を代用
            # (自分+両側1台ずつ、または自分+片側2台＝どちらも計3台)。
            elif not in_side_zone and car_left_right in (4, 5, 6):
                if _now3 - straight_sbs_warned > 20:
                    _publish_or_stage({'type': 'radio', 'trigger': 'multi_car_straight', 'message': 'Three wide. Watch the space.'})
                    straight_sbs_warned = _now3
                    last_battle_global = _now3

        # ── タイヤ詳細（4輪×内中外温度＋摩耗）と損傷代理(修理所要秒) ──
        # 項目7：「右フロント垂れてる」「損傷は？」に実データで答えるため。聞かれた時だけ使う。
        _tire_measurement_available = bool(
            driver_state == 'garage'
            or (player_track_surface == 1
                and isinstance(_speech_speed, (int, float))
                and _speech_speed < 1.0))
        _tire_measurement_session_time = (
            reader.read_double('SessionTime')
            if _tire_measurement_available else None)

        def _tire(corner):
            # 温度[内,中,外]と摩耗残%[内,中,外]。%は0-1で来るので100倍。
            t = [reader.read_float(corner+'tempCL'), reader.read_float(corner+'tempCM'), reader.read_float(corner+'tempCR')]
            w = [reader.read_float(corner+'wearL'), reader.read_float(corner+'wearM'), reader.read_float(corner+'wearR')]
            # ★2026-07-16：iRacingは走行中はタイヤ温度を出さず、内中外すべて完全同一のデフォルト値
            #   (≈39.4)を返す。本物はピット入庫時のみで、必ず内≠中≠外のグラデーションを持つ。
            #   3点が完全一致＝デフォルト＝「未取得」とみなし温度はNoneにする（39.4の捏造報告を根絶）。
            if t[0] is not None and t[0] == t[1] == t[2]:
                t = [None, None, None]
            t = [round(x,1) if x is not None and _tire_measurement_available else None for x in t]
            w = [round(x*100,1) if x is not None and _tire_measurement_available else None for x in w]
            return {'t': t, 'w': w}
        tires = {'lf': _tire('LF'), 'rf': _tire('RF'), 'lr': _tire('LR'), 'rr': _tire('RR')}
        if _tire_measurement_available:
            _wear_points = []
            for _corner, _detail in tires.items():
                for _wear in _detail.get('w', []):
                    if isinstance(_wear, (int, float)):
                        _wear_points.append((_wear, _corner))
            if _wear_points:
                _worst_wear, _worst_corner = min(_wear_points, key=lambda item: item[0])
                _corner_name = {'lf': '左フロント', 'rf': '右フロント',
                                'lr': '左リア', 'rr': '右リア'}[_worst_corner]
                last_tire_report = {
                    'summary': '%s最小%.1f%%。負担確認。' % (
                        _corner_name, _worst_wear),
                    'measured_at_session_s': _tire_measurement_session_time,
                }
        repair_mand = reader.read_float('PitRepairLeft')      # 義務修理の残り秒（>0=要修理の損傷あり）
        repair_opt  = reader.read_float('PitOptRepairLeft')   # 任意修理の残り秒
        damage_s = round((repair_mand or 0) + (repair_opt or 0), 1)

        # ── 1位のペース追跡（タイムサーティン耐久レースの終了予測用・2026-07-12 Yujiと設計合意） ──
        # 時間制レース（3時間耐久等）は、1位が残り時間内にあと何周走ってチェッカーを受けるかで
        # 初めて最終周回数が決まる。自分がピット中で戦略判断している時こそ知りたい数字なので、
        # 自分のonTrack状態に関係なく毎周期更新する（下のfuel_strategy計算で使う）。
        car_positions = reader.read_int_array('CarIdxPosition', 64)
        car_laps_all  = reader.read_int_array('CarIdxLap', 64)
        car_dist_all = reader.read_float_array('CarIdxLapDistPct', 64)
        car_on_pitroad_all = reader.read_int_array('CarIdxOnPitRoad', 64)
        car_surface_all = reader.read_int_array('CarIdxTrackSurface', 64)
        car_last_laps_all = reader.read_float_array('CarIdxLastLapTime', 64)
        # U1：全車snapshot（1Hz＋イベント）。配列は従来の読取とは別に「同一世代」で読み直す。失敗しても以降の処理は続ける。
        if field_pipeline is not None:
            try:
                _fr = field_roster.step(time.time(), cur_snum, reader.session_info_update(),
                                        lambda: _field_roster_refresh(reader, race_instance_fallback_id))
                field_pipeline.step(
                    reader, now=time.time(),
                    ctx={'race_instance_id': _fr['race_id'], 'session_num': cur_snum,
                         'epoch': canonical_mod.PROCESS_EPOCH, 'frame_sequence': _source_frame_sequence},
                    roster=_fr['roster'], roster_session_num=_fr['roster_session_num'], roster_update=_fr['roster_update'],
                    roster_confirmed=_fr['confirmed'], player_idx=player_car_idx,
                    send=_publish_or_stage)
                # このデバッグログと全車記録ファイルを後から対応付けられるよう、開いたファイル名を残す。
                for _field_name in field_pipeline.recorder.files[field_files_logged:]:
                    log("FIELD LOG: file=%s" % _field_name)
                    field_files_logged += 1
                # 60秒ごとに記録の健全性を既存のデバッグログへ1行（書込み失敗・間引き・キュー溢れ・停止を後から読めるように）
                if time.time() - field_stat_log_at >= 60.0:
                    field_stat_log_at = time.time()
                    _fs = field_pipeline.summary()
                    log("FIELD LOG stats: emitted=%s sent=%s invalid_not_used=%s lines=%s bytes=%s files=%s dropped_queue=%s decimated=%s write_failures=%s stopped=%s" % (
                        _fs.get('emitted'), _fs.get('sent'), _fs.get('invalid_not_used'), _fs.get('lines'), _fs.get('run_bytes'), len(_fs.get('files') or []),
                        _fs.get('dropped_queue_full'), _fs.get('dropped_decimated'), _fs.get('write_failures'), _fs.get('stopped')))
            except Exception as _field_step_err:
                log("FIELD LOG: step failed (%s)" % repr(_field_step_err)[:120])
        # Final Lap authorityは総合順位1位のみ。クラス順位や
        # max(CarIdxLap)フォールバックを混ぜると時間制混走で1周早くなる。
        overall_leader_idx = None
        if car_positions and car_laps_all:
            for _pidx, _ppos in enumerate(car_positions):
                if (_ppos == 1 and _pidx < len(car_laps_all)
                        and car_laps_all[_pidx] is not None
                        and car_laps_all[_pidx] > 0):
                    overall_leader_idx = _pidx
                    break
        # ★2026-07-19 リーダー検出の堅牢化：位置1が"幽霊"(CarIdxLap<=0=コース上に居ない)を指すことがある
        #   (Interlagos実走でleader_lap=-1が連発)。位置1でも周回が有効な車を優先し、ダメなら
        #   「コース上で最も進んでる車(max CarIdxLap)」を実質リーダーとして採用してNoneを避ける。
        leader_idx = None
        if car_positions:
            for _pidx, _ppos in enumerate(car_positions):
                if _ppos == 1 and car_laps_all and _pidx < len(car_laps_all) and car_laps_all[_pidx] is not None and car_laps_all[_pidx] > 0:
                    leader_idx = _pidx
                    break
            if leader_idx is None:   # 位置1が無効→コース上で最も周回が進んだ車を実質リーダーに
                for _pidx, _ppos in enumerate(car_positions):
                    if _ppos == 1:
                        leader_idx = _pidx   # 診断用に位置1のindexは拾っておく（leader_lapは下で無効化される）
                        break
                if car_laps_all:
                    _best_lap, _best_idx = 0, None
                    for _ci, _cl in enumerate(car_laps_all):
                        if _cl is not None and _cl > _best_lap:
                            _best_lap, _best_idx = _cl, _ci
                    if _best_idx is not None:
                        leader_idx = _best_idx
        leader_lap = None
        if leader_idx is not None and car_laps_all and leader_idx < len(car_laps_all):
            _ll = car_laps_all[leader_idx]
            # ★2026-07-19 leader_lap=-1根絶：CarIdxLapが-1＝その車はコース上に居ない(ペースカー/未接続/ガレージ)。
            #   位置1がそういう"幽霊"を指すと leader_lap=-1 が残り周回推定を全部0に毒す(Interlagos実走で発覚)。
            #   0以下は無効としてNoneのままにし、下でown-paceフォールバックへ落とす。
            if _ll is not None and _ll > 0:
                leader_lap = _ll
            else:
                log("LEADER DIAG: pos1 idx=%s but CarIdxLap=%s (幽霊/ペースカー疑い) -> leader_lap無効化" % (leader_idx, _ll))
        if leader_idx is not None:
            _leader_llt = reader.read_float_array('CarIdxLastLapTime', 64)
            if _leader_llt and leader_idx < len(_leader_llt):
                _llt = _leader_llt[leader_idx]
                # 20〜600秒の妥当範囲のみ・同じ値の重複積み上げ防止（他の履歴と同じ異常値対策）
                if _llt and 20 < _llt < 600 and _llt != leader_last_laptime_seen:
                    leader_lap_time_hist.append(_llt)
                    if len(leader_lap_time_hist) > 5:
                        leader_lap_time_hist.pop(0)
                    leader_last_laptime_seen = _llt

        # ── 診断ログ：データが実際に読めているか5秒ごとに表示 ──
        debug_counter += 1
        if debug_counter >= 50:
            debug_counter = 0
            spd = reader.read_float('Speed')
            # ★2026-07-12追加（耐久データログ）：OnTrack:Falseのまま実は走行中だった謎の固着
            #   （八木さんの耐久ログで発覚・約56分間Speed/Pos/LapTimeは動いてるのにOnTrack/Lapだけ
            #   固着）を次回再現時に切り分けられるよう、生のOnPit/SessionState/driver_state/燃料も出す。
            log("DATA CHECK -> Lap:" + str(lap) + " Pos:" + str(pos) +
                " LastLap:" + str(lapTime) + " Speed:" + str(round(spd,1) if spd else None) +
                " OnTrack:" + str(onTrack) + " OnPit:" + str(onPit) +
                " SessState:" + str(cur_ss) + " DriverState:" + str(driver_state) +
                " Fuel:" + str(round(fuel,1) if fuel is not None else None) +
                " CarIdx:" + str(player_car_idx) +   # 担当車の把握確認用
                " gapAhead:" + str(nearest_ahead_gap) + " gapBehind:" + str(nearest_behind_gap) +
                " TrackT:" + str(track_temp_c) + " AirT:" + str(air_temp_c) +   # 天候読み取り確認用
                # ★2026-07-16追加：タイヤ温度誤読(Yuji/まーぼー指摘)の切り分け。carcass温度(CM)が周回で
                #   上がるか毎周期ログ→「固着なら本当のバグ」「上昇するならカーカス物理で正常(表面と別物)」を確定させる。
                " TireCM(LF/RF/LR/RR):" + str(lfTemp) + "/" + str(rfTemp) + "/" + str(lrTemp) + "/" + str(rrTemp))

            # ★2026-07-16診断：走行中に「temp」を含む全変数を実値付きで吐く。tempCM(=39.4)が何で、
            #   接地面の70-85℃を示す変数がどれかを推測ゼロで特定するため（Yujiの正しい指摘の裏取り）。
            #   走行中のみ・DATA CHECKと同じ5秒間隔。正解変数が判明したら削除する。
            if onTrack:
                try:
                    tv = reader.dump_temp_vars()
                    if tv:
                        log("TEMP VARS -> " + " ".join(k + "=" + str(v) for k, v in tv.items()))
                except Exception as _e:
                    log("TEMP VARS dump error: " + str(_e))


        # ── ラップ完了検知：LapLastLapTime の「値が変わった瞬間」で発火 ──
        # 【重要】Lapカウンター増加で発火すると、iRacingのLapLastLapTime更新が
        #   1tick遅れるため「1周前のタイムを1周遅れて」報告する旧バグが出る。
        #   LapLastLapTime が新しい有効値に変わった瞬間なら、それが今完了したラップ＝ズレも遅延もゼロ。
        lap_time_changed = (
            lapTime is not None and lapTime > 0 and
            (last_lap_time is None or abs(lapTime - last_lap_time) > 0.001)
        )
        prev_current_lap = currentLap  # 互換性のため残す（使用しない）

        # 予選の他車情報は、単独走行方式でもSDK上に他車が存在して見えるため警告根拠にしない。
        # チェッカー後に自車がS/Fを通過し、QualifyResultsInfoの検証済み順位が届いてから
        # 一度だけ暫定結果を読む。順位が取れなければ推測も代替値も使わず沈黙する。
        if (is_qualifying_session and cur_ss in (5, 6) and lap_time_changed
                and last_lap_time is not None):
            qualifying_checker_crossed = True
        # Observe a full solo run before counting two timed laps. Lap at pit
        # exit is the outlap; its next crossing starts timed lap one.
        if is_qualifying_session and 'open' not in cur_sess_type.lower():
            if onPit is True:
                qualifying_outlap = None
            elif (qualifying_prev_on_pit is True and onPit is False
                  and onTrack is True and type(_wo008_raw_lap) is int):
                qualifying_outlap = _wo008_raw_lap
            if onPit is not None:
                qualifying_prev_on_pit = onPit
        _two_qualifying_laps = (
            qualifying_outlap is not None and onTrack is True and onPit is False
            and type(_wo008_raw_lap) is int and _wo008_raw_lap >= qualifying_outlap + 3)
        if (is_qualifying_session and (qualifying_checker_crossed or _two_qualifying_laps)
                and qualifying_result_announced_for != cur_snum
                and isinstance(latest_qualifying_result, dict)
                and latest_qualifying_result.get('status') == 'valid'):
            _q_class = latest_qualifying_result.get('class_position')
            _q_overall = latest_qualifying_result.get('overall_position')
            _q_class = _q_class if type(_q_class) is int and _q_class > 0 else None
            _q_overall = _q_overall if type(_q_overall) is int and _q_overall > 0 else None
            _q_mixed = latest_qualifying_result.get('mixed_classes') is True
            _q_rank_available = ((_q_class is not None and _q_overall is not None) if _q_mixed
                                 else (_q_class is not None or _q_overall is not None))
            if _q_rank_available:
                if _q_class is not None and _q_overall is not None and (_q_mixed or _q_class != _q_overall):
                    _q_msg = 'Provisional qualifying result, class P%d, overall P%d.' % (_q_class, _q_overall)
                else:
                    _q_pos = _q_class if _q_class is not None else _q_overall
                    _q_msg = 'Provisional qualifying result, P%d.' % _q_pos
                _publish_or_stage({'type': 'radio', 'trigger': 'qualifying_provisional_result',
                           'class_pos': _q_class, 'overall_pos': _q_overall, 'mixed_classes': _q_mixed,
                           'message': _q_msg})
                qualifying_result_announced_for = cur_snum
                log('QUALIFY RESULT announced: ' + _q_msg)

        # ── セクター計測（走行中は黙る・ラップ完了時にデータのみ送信）──
        if sector_bounds and onTrack:
            try:
                dist = reader.read_float('LapDistPct')
                stime = reader.read_double('SessionTime')
                if dist is not None and stime is not None and dist >= 0:
                    # 現在のセクター番号（dist以下で最大の境界のindex）
                    idx = 0
                    for i, b in enumerate(sector_bounds):
                        if dist >= b:
                            idx = i
                    if cur_sector is None:
                        cur_sector = idx
                        sector_entry_time = stime
                    elif idx != cur_sector:
                        st = stime - sector_entry_time if sector_entry_time is not None else 0
                        if 0 < st < 600:
                            while len(lap_sector_times) <= cur_sector:
                                lap_sector_times.append(None)
                            lap_sector_times[cur_sector] = st
                        sector_entry_time = stime
                        # スタート地点に戻った（idx < cur_sector）= ラップ完了 → データ送信
                        if idx < cur_sector and lap_sector_times:
                            secs = []
                            for i, t_ in enumerate(lap_sector_times):
                                if t_ is None:
                                    continue
                                pb = best_sectors[i] if i < len(best_sectors) else None
                                delta = round(t_ - pb, 2) if pb else 0.0
                                is_best = (pb is None or t_ < pb)
                                if is_best and i < len(best_sectors):
                                    best_sectors[i] = t_
                                secs.append({'sector': i + 1, 'time': round(t_, 2),
                                             'delta': delta, 'best': is_best})
                            if secs:
                                _publish_or_stage({'type': 'lap_sectors', 'sectors': secs})
                            lap_sector_times = []
                        cur_sector = idx
            except Exception:
                pass

        # ── ラップタイム処理（LapLastLapTimeの値変化＝ライン通過直後に即発火）──
        # スタートライン通過で上がったタイムは、コースに関係なく即座にそのまま読み上げる。
        # （最初の1本もアウトラップ扱いで握りつぶさない。1周目はfirst_lap=Baselineとしてコール）
        # ※onTrack必須：ガレージ/グリッド/牽引中(OnTrack:False)のゴミラップ値を弾く。
        # ── 燃料to-フィニッシュ戦略計算（ラップ完了ごとに更新）──
        # 直近5周の平均消費量から、残り周回を走り切れるかを算出。数値は捏造せずここで計算した
        # 実測値のみをClaudeへ渡す(prompts.jsのliveNote経由)。
        if lap_time_changed and onTrack:
            # ★Codex限定レビュー P1(#3b)：有効周（クリーン周）の判定を、燃費履歴を積む
            #   前に確定させる。以前はこの判定が下の別ブロック（ラップタイム読み上げ側）
            #   にしか無く、Phase E の baseline / median は「20〜600秒」という緩い条件の
            #   履歴を使っていた。ピット周・アウトラップ・接触周・off-track周が混ざるため、
            #   要件の「直近3〜5有効周」を満たしていなかった。
            #   ここで確定した値を、下のラップタイム読み上げブロックも共有する。
            if _lap_start_incidents is None:
                _incidents_this_lap = 0
            elif isinstance(incidents, int):
                _incidents_this_lap = max(0, incidents - _lap_start_incidents)
            else:
                _incidents_this_lap = 0
            _lap_valid_clean = bool(
                _incidents_this_lap == 0
                and not _lap_had_pit_road
                and not _lap_had_pit_road_prev  # out lap
                and not _lap_had_off_track)

            _fuel_used_this_lap = None
            if fuel is not None:
                if fuel_at_lap_start is not None:
                    used = fuel_at_lap_start - fuel
                    # アウト/インラップ(ピット通過周)はピットレーン低速でクリーンラップより消費が
                    # 少なく、平均を過小評価する(2026/7/7実走で2.5L誤表示・実3.8Lの主因)。除外する。
                    if 0 < used < 20 and not pit_this_lap:
                        fuel_per_lap_hist.append(used)
                        if len(fuel_per_lap_hist) > 5:
                            fuel_per_lap_hist.pop(0)
                    if 0 < used < 20:
                        _fuel_used_this_lap = used
                fuel_at_lap_start = fuel
            pit_this_lap = False  # 次の周の判定用にリセット

            # ★Codex限定レビュー P1(#3b)：baseline と median は同一の有効周集合から作る。
            #   燃費とラップタイムの両方が揃った有効周だけを、同じ周に、同時に積む。
            #   片方だけ積むと2つの履歴が別の周を指し、「同一集合」ではなくなる。
            if (_lap_valid_clean and _fuel_used_this_lap is not None
                    and lapTime and 20 < lapTime < 600):
                clean_fuel_per_lap_hist.append(_fuel_used_this_lap)
                clean_lap_time_hist.append(lapTime)
                if len(clean_fuel_per_lap_hist) > 5:
                    clean_fuel_per_lap_hist.pop(0)
                if len(clean_lap_time_hist) > 5:
                    clean_lap_time_hist.pop(0)
                log('CLEAN LAP SAMPLE lap=%s fuel_used=%.3f lap_time=%.3f n=%d'
                    % (lap, _fuel_used_this_lap, lapTime, len(clean_lap_time_hist)))

            # ★Build 266 Phase E トリガー①：当日クリーン3周が初めて揃った瞬間、
            #   baseline_fuel_l_per_lap / baseline_pace_s を確定し一度だけ recalculate する。
            # ★Codex限定レビュー P1(#3a)：旧実装は `len(fuel_per_lap_hist) == 3` で発火し、
            #   その時点ではラップタイム履歴がまだ2本しか無いため baseline_pace_s が None の
            #   まま確定してしまい、以後 `== 3` を二度と満たさないので永久に None で固定され、
            #   pace_deviation が一度も発火できなかった。両方が3本揃ってから、同じ集合で
            #   一度だけ確定する（`>=` + should_recalculate の dedupe で一度だけになる）。
            if (len(clean_fuel_per_lap_hist) >= 3 and len(clean_lap_time_hist) >= 3
                    and session_race_state_mod.should_recalculate(
                        _session_race_state, 'clean_3_laps_established')):
                _recalc_baseline_fuel = session_race_state_mod.recent_median(
                    clean_fuel_per_lap_hist)
                _recalc_baseline_pace = session_race_state_mod.recent_median(
                    clean_lap_time_hist)
                # ★Codex差戻し#2：ここでは基準値だけ確定し、Plan再計算はフレーム後半で
                #   最新の権威データ（残り周回・容量・リジョイン予測）を使って実行する。
                _pending_recalc_baselines = {
                    'fuel': _recalc_baseline_fuel, 'pace': _recalc_baseline_pace}
                _pending_recalculations = queue_recalculation(
                    _pending_recalculations,
                    reason='clean_3_laps_established', dedupe_key=None)

            # ⚠️2026/7/5判明バグ：ラップ切り替わり直後の瞬間的なlapTime単発値をそのまま使うと、
            # 稀に異常に小さい値を拾って「20分で78周」のような物理的にありえない残り周回数を
            # 算出してしまう(Yuji実走IMSAテストで発覚・致命的)。妥当な範囲(20秒〜600秒)のラップ
            # タイムだけ履歴に積み、直近3周の平均を使うことで単発の異常値に引きずられなくする。
            if lapTime and 20 < lapTime < 600:
                lap_time_hist.append(lapTime)
                if len(lap_time_hist) > 5:
                    lap_time_hist.pop(0)

            # ★Build 266 Codex差戻し#3：燃費／ペース乖離の自動監視。
            #   純関数を用意しただけでは配線とは呼べない、という差戻しへの対応。
            #   周回が確定するたびに「直近3〜5有効周の中央値」と基準値を比較し、
            #   しきい値を跨いだ時だけ recalculate を1回引く。
            #   ・毎フレームではなく周回確定時にだけ評価する（brief「毎frame再計算しない」）
            #   ・同一乖離での毎周再発話を防ぐため、dedupe_key に episode と step を使う
            #     step  = しきい値の何倍離れているか（悪化したら再発火する）
            #     episode = 一度許容内へ戻ってから再び乖離した回数（再武装）
            #   ・基準値が未確定（クリーン3周前）の間は評価しない
            for _dev_kind, _dev_baseline, _dev_recent, _dev_threshold in (
                ('fuel_deviation',
                 _session_race_state.get('baseline_fuel_l_per_lap'),
                 session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
                 session_race_state_mod.FUEL_DEVIATION_L_PER_LAP),
                ('pace_deviation',
                 _session_race_state.get('baseline_pace_s'),
                 session_race_state_mod.recent_median(clean_lap_time_hist),
                 session_race_state_mod.PACE_DEVIATION_S),
            ):
                _dev_episode = (_fuel_dev_episode if _dev_kind == 'fuel_deviation'
                                else _pace_dev_episode)
                # 判定そのものは session_race_state 側の純関数に持たせる。
                # bridge にインラインで書くと「実配線だが挙動を試験できない」形になり、
                # 静的な文字列一致でしか裏が取れなくなる（Codex差戻し#3/#6の趣旨）。
                _dev_fire, _dev_key, _dev_next_episode = (
                    session_race_state_mod.next_deviation_trigger(
                        _session_race_state, reason=_dev_kind,
                        baseline=_dev_baseline, recent=_dev_recent,
                        threshold=_dev_threshold, episode=_dev_episode))
                if _dev_kind == 'fuel_deviation':
                    _fuel_dev_episode = _dev_next_episode
                else:
                    _pace_dev_episode = _dev_next_episode
                if not _dev_fire:
                    continue
                _session_race_state = session_race_state_mod.invalidate_assumptions(
                    _session_race_state, _dev_kind)
                _pending_recalculations = queue_recalculation(
                    _pending_recalculations, reason=_dev_kind, dedupe_key=_dev_key)

            # ── Final Lap / Last 5-3-1（燃料履歴とは独立）────────────────
            # 時間制マルチクラスでは総合首位のチェッカー時刻と、自車が次に
            # S/Fを通る時刻を壁時計上で比較する。周回番号の差し引きや
            # ceil(timeRemain / own pace) は、ラップダウン車を1周早くするため
            # Final Lapの根拠には使わない。
            _driver_dist = None
            _leader_dist = None
            if (car_dist_all and 0 <= player_car_idx < len(car_dist_all)):
                _driver_dist = car_dist_all[player_car_idx]
            if (car_dist_all and overall_leader_idx is not None
                    and overall_leader_idx < len(car_dist_all)):
                _leader_dist = car_dist_all[overall_leader_idx]

            _leader_on_pit = True
            if overall_leader_idx is not None:
                _leader_pit_flag = (
                    bool(car_on_pitroad_all[overall_leader_idx])
                    if car_on_pitroad_all
                    and overall_leader_idx < len(car_on_pitroad_all)
                    else False)
                _leader_surface = (
                    car_surface_all[overall_leader_idx]
                    if car_surface_all
                    and overall_leader_idx < len(car_surface_all)
                    else None)
                # AI leaders can expose an unavailable TrackSurface while
                # position/lap progress remains valid.  Do not suppress every
                # Final Lap call on that single weak signal.
                _leader_on_pit = final_lap.leader_is_inactive(
                    on_pit_road=_leader_pit_flag,
                    track_surface=_leader_surface,
                    lap=(car_laps_all[overall_leader_idx]
                         if car_laps_all and overall_leader_idx < len(car_laps_all)
                         else None),
                    lap_dist_pct=_leader_dist,
                    overall_position=(car_positions[overall_leader_idx]
                                      if car_positions and overall_leader_idx < len(car_positions)
                                      else None))

            # ★B314：ピット周が混ざっても引きずられないよう中央値（final_lap.forecast_pace）。
            _driver_avg_lap = final_lap.forecast_pace(lap_time_hist)
            _leader_avg_lap = final_lap.forecast_pace(leader_lap_time_hist)
            _timed_final_eval = final_lap.evaluate_final_lap_for_driver(
                driver_lap_dist_pct=_driver_dist,
                leader_lap_dist_pct=_leader_dist,
                driver_avg_lap_s=_driver_avg_lap,
                leader_avg_lap_s=_leader_avg_lap,
                session_time_remain_s=timeRemain,
                session_laps_remain_for_leader=reader.read_int('SessionLapsRemain'),
                is_time_race=_is_time_race,
                lifecycle_state=lifecycle_state,
                final_lap_already_announced=bool(
                    final_lap_notice_sent.get(1, False)),
                is_driver_overall_leader=(
                    overall_leader_idx is not None
                    and player_car_idx == overall_leader_idx),
                driver_pace_sample_count=len(lap_time_hist),
                leader_pace_sample_count=len(leader_lap_time_hist),
                driver_in_pit_or_garage=(
                    bool(onPit) or driver_state == 'garage'),
                leader_in_pit_or_garage=_leader_on_pit,
                driver_lap=lap,
                leader_lap=leader_lap)

            _timed_eval_session_s = reader.read_double('SessionTime')
            if _timed_final_eval.get('confidence') == final_lap.CONFIDENCE_MODEL_VALID:
                _last_valid_timed_finish = dict(_timed_final_eval)
                _last_valid_timed_finish['evaluated_session_time_s'] = _timed_eval_session_s
            elif (_is_time_race
                  and _timed_final_eval.get('reason') == 'driver_off_racing_line'
                  and isinstance(_last_valid_timed_finish, dict)
                  and isinstance(_timed_eval_session_s, (int, float))):
                _previous_at_s = _last_valid_timed_finish.get('evaluated_session_time_s')
                _carried_finish = final_lap.carry_forward_finish_projection(
                    _last_valid_timed_finish,
                    elapsed_session_s=(
                        _timed_eval_session_s - _previous_at_s
                        if isinstance(_previous_at_s, (int, float)) else None),
                    driver_lap_dist_pct=_driver_dist,
                    driver_avg_lap_s=_driver_avg_lap)
                if (_carried_finish.get('confidence')
                        == final_lap.CONFIDENCE_MODEL_CARRIED):
                    _timed_final_eval = _carried_finish
                    log('FINAL LAP continuity: using bounded pre-pit checker '
                        'projection at lap=%s crossings=%s'
                        % (lap, _timed_final_eval.get(
                            'estimated_crossings_to_finish')))

            if _is_time_race:
                _timed_final_eval = dict(_timed_final_eval, evaluated_lap=int(lap)
                                         if isinstance(lap, (int, float)) else None)
            elif _laps_total_ok and isinstance(lap, (int, float)):
                _lap_finish_eval = final_lap.evaluate_lap_race_finish(
                    total_laps=lapsTot, current_lap=max(1, int(lap)),
                    own_lap_dist_pct=_driver_dist, own_pace_s=_driver_avg_lap,
                    leader_lap=(car_laps_all[overall_leader_idx]
                                if car_laps_all and overall_leader_idx is not None
                                and overall_leader_idx < len(car_laps_all) else None),
                    leader_lap_dist_pct=None if _leader_on_pit else _leader_dist,
                    leader_pace_s=(_leader_avg_lap
                                   if len(leader_lap_time_hist) >= final_lap.MIN_PACE_SAMPLES else None),
                    is_driver_overall_leader=(
                        None if overall_leader_idx is None else overall_leader_idx == player_car_idx))
                _milestone_laps, _lap_finish_upper = final_lap.lap_race_crossings_now(
                    _lap_finish_eval, max(1, int(lap)), lapsTot)
            _milestone_laps = final_lap.select_milestone_laps(
                _is_time_race, _timed_final_eval, _milestone_laps)
            _milestone, _crossed = final_lap.select_milestone(
                _milestone_laps, lifecycle_state, final_lap_notice_sent)
            if _milestone is not None:
                _msg = ('Final lap.' if _milestone == 1
                        else '%d laps to go.' % _milestone)
                _final_result = _publish_or_stage({
                    'type': 'radio',
                    'trigger': 'final_lap_notice',
                    'laps_remaining': _milestone,
                    'pos': pos,
                    'message': _msg,
                })
                final_lap_notice_sent = (
                    final_lap.commit_milestone_after_dispatch(
                        final_lap_notice_sent, _crossed, _final_result))
                # ★Build 266 Phase E トリガー⑦：ファイナルラップ確定で一度だけ再計算し、
                #   以降の Plan 選択・給油コールを閉じる（session_race_state.push_allowed とは
                #   別の"確定後は新規戦略を出さない"ゲート。実際のブロックは既存の
                #   race_lifecycle / final-lap 抑止経路が担う。ここは記録のみ）。
                if (_milestone == 1
                        and session_race_state_mod.should_recalculate(
                            _session_race_state, 'final_lap_or_checker')):
                    _session_race_state = session_race_state_mod.recalculate_strategy(
                        _session_race_state, reason='final_lap_or_checker',
                        baseline_fuel_l_per_lap=_session_race_state.get('baseline_fuel_l_per_lap'),
                        recent_fuel_l_per_lap=_session_race_state.get('recent_fuel_l_per_lap'),
                        baseline_pace_s=_session_race_state.get('baseline_pace_s'),
                        recent_pace_s=_session_race_state.get('recent_pace_s'),
                        previous_plan=_session_race_state.get('active_plan'),
                        selected_plan=_session_race_state.get('active_plan'),
                        driver_message=None,
                        session_time_s=reader.read_double('SessionTime'),
                        lap=int(lap) if isinstance(lap, (int, float)) else None)
                    log(session_race_state_mod.format_recalculation_trace(
                        _session_race_state['last_recalculation']).replace('\n', ' | '))
            if _is_time_race:
                log("FINAL LAP DIAG lap=%s leaderIdx=%s driverDist=%s leaderDist=%s "
                    "driverAvg=%s leaderAvg=%s timeRem=%s crossings=%s reason=%s confidence=%s"
                    % (
                        lap, overall_leader_idx, _driver_dist, _leader_dist,
                        round(_driver_avg_lap, 2)
                        if _driver_avg_lap is not None else None,
                        round(_leader_avg_lap, 2)
                        if _leader_avg_lap is not None else None,
                        round(timeRemain, 2)
                        if timeRemain is not None else None,
                        _timed_final_eval.get(
                            'estimated_crossings_to_finish'),
                        _timed_final_eval.get('reason'),
                        _timed_final_eval.get('confidence')))

            if fuel_per_lap_hist and fuel is not None:
                avg_fuel_lap = sum(fuel_per_lap_hist) / len(fuel_per_lap_hist)
                # ── ①消費量は「クリーンラップ1本でも」即Lunaへ送る（短いレース対応・2-4周で読めるように）──
                # レース長(残り周回)が分からなくても、燃料残量÷消費量で「あと何周走れるか」は出せる。
                # これを常に持たせることで、練習/テストドライブや序盤でも燃料を把握できる（捏造防止）。
                laps_of_fuel_left = round(fuel / avg_fuel_lap, 1) if avg_fuel_lap > 0 else None
                _recommendation_sources['fuel_strategy']={'source_frame_sequence':_source_frame_sequence,'session_time_s':_race_facts_snapshot['source_frame']['session_time_s']}
                fuel_strategy = {
                    'avg_fuel_per_lap': round(avg_fuel_lap, 2),
                    'laps_of_fuel_left': laps_of_fuel_left,   # 現燃料であと何周走れるか（レース長不要）
                    'clean_laps_sampled': len(clean_fuel_per_lap_hist),
                    'strict_clean_laps_sampled': len(clean_fuel_per_lap_hist),
                    'strict_clean_avg_fuel_per_lap': (round(sum(clean_fuel_per_lap_hist)/len(clean_fuel_per_lap_hist),3) if clean_fuel_per_lap_hist else None),
                    'measured_laps_sampled': len(fuel_per_lap_hist),
                    'fuel_sample_basis': 'pit_excluded_measured',
                    'evaluated_fuel_l': round(fuel, 3),
                    'evaluated_lap': int(lap) if isinstance(lap, (int, float)) else None,
                }
                # ── ② to-finish authorityはFinal Lap Unitと完全共有 ──
                # 時間制でモデルが不成立なら _milestone_laps=None のまま。
                # own-paceや周回番号差へ戻して「分からない」を数字に変換しない。
                _fuel_eval = fuel_strategy_mod.evaluate_fuel_to_finish(
                    fuel_level_l=fuel,
                    avg_fuel_per_lap_l=avg_fuel_lap,
                    estimated_crossings_to_finish=_milestone_laps,
                    clean_laps_sampled=len(fuel_per_lap_hist),
                    lifecycle_state=lifecycle_state,
                    previous_band=fuel_warning_band)
                if _fuel_eval.get('available'):
                    fuel_strategy.update({
                        'estimated_crossings_to_finish': _milestone_laps,
                        'laps_remaining_est': _milestone_laps,
                        'finish_basis': (
                            'overall_leader_clock'
                            if _is_time_race else 'laps_total'),
                        'required_fuel_l': _fuel_eval['required_fuel_l'],
                        'fuel_needed': _fuel_eval['required_fuel_l'],
                        'margin_l': _fuel_eval['margin_l'],
                        'reserve_l': _fuel_eval['reserve_l'],
                        'fuel_band': _fuel_eval['band'],
                        'pit_required': (
                            _fuel_eval['band']
                            == fuel_strategy_mod.CRITICAL),
                        # This is the number the driver must set in iRacing,
                        # not merely the total fuel needed to finish.
                        'add_fuel_l': round(max(0.0, -_fuel_eval['margin_l']), 3),
                    })
                elif _is_time_race:
                    # Before the Final Lap unit can prove the exact checker
                    # crossing, drivers still need a safe fuel plan.  This is
                    # explicitly provisional: whole laps to time zero plus a
                    # possible final lap, never a fabricated official lap
                    # count or a replacement for the checker authority.
                    _avg_lap_for_fuel = final_lap.forecast_pace(lap_time_hist)
                    _provisional = fuel_strategy_mod.estimate_timed_fuel_provisional(
                        fuel_level_l=fuel,
                        avg_fuel_per_lap_l=avg_fuel_lap,
                        time_remaining_s=timeRemain,
                        avg_lap_time_s=_avg_lap_for_fuel,
                        clean_laps_sampled=len(fuel_per_lap_hist))
                    if _provisional.get('available'):
                        fuel_strategy.update({
                            'provisional': True,
                            'provisional_laps_to_time_expiry': _provisional['estimated_laps'],
                            'required_fuel_l': _provisional['required_fuel_l'],
                            'fuel_needed': _provisional['required_fuel_l'],
                            'margin_l': _provisional['margin_l'],
                            'reserve_l': _provisional['reserve_l'],
                            'finish_basis': _provisional['basis'],
                            'pit_required': _provisional['margin_l'] < 0,
                            'add_fuel_l': round(max(0.0, -_provisional['margin_l']), 3),
                        })

                # B314：停止する時に残す量＝運用予備と「上側予測の追加距離」の大きい方（足し合わせない）。
                _eval_central, _eval_upper = repeat_stop_crossings(
                    is_time_race=_is_time_race, lap_crossings=(_milestone_laps, _lap_finish_upper),
                    fuel_strategy=fuel_strategy, timed_evaluation=_timed_final_eval, current_lap=lap)
                if _eval_central is not None:
                    fuel_strategy['crossings_upper'] = _eval_upper
                    # 315（Monza 12/3）：リーダー基準が無い時間帯も、給油直後の結論は暫定の周回数で伝える（画面側は給油後の一言だけに使う）。
                    if not isinstance(fuel_strategy.get('estimated_crossings_to_finish'), int):
                        fuel_strategy['provisional_crossings'] = [_eval_central, _eval_upper]
                    fuel_strategy['amount_reserve_l'] = fuel_strategy_mod.stop_reserve_l(
                        fuel_strategy.get('avg_fuel_per_lap'), _eval_central, _eval_upper)

                # Build 272: translate the whole-race fuel total into a
                # current-stint horizon before any pit-now authority runs.
                # A 12-hour race can correctly require 400+ litres overall;
                # that total must never be compared with one tank to produce
                # an immediate box call.
                _endurance_crossings = fuel_strategy.get(
                    'estimated_crossings_to_finish')
                if not isinstance(_endurance_crossings, int):
                    _endurance_crossings = fuel_strategy.get(
                        'provisional_laps_to_time_expiry')
                _race_progress_fraction = None
                if (_is_time_race
                        and isinstance(_configured_duration_s, (int, float))
                        and _configured_duration_s > 0
                        and isinstance(timeRemain, (int, float))):
                    _race_progress_fraction = max(0.0, min(
                        1.0, 1.0 - float(timeRemain) / _configured_duration_s))
                elif (isinstance(lapsTot, int) and lapsTot > 0
                      and isinstance(lap, int) and lap >= 0):
                    _race_progress_fraction = max(0.0, min(
                        1.0, float(lap) / lapsTot))
                _endurance_plan = endurance_fuel_mod.evaluate(
                    fuel_level_l=fuel,
                    avg_fuel_per_lap_l=avg_fuel_lap,
                    crossings_to_finish=_endurance_crossings,
                    effective_capacity_l=session_effective_fuel_capacity_l,
                    reserve_l=fuel_strategy.get('reserve_l', 0.5),
                    race_progress_fraction=_race_progress_fraction)
                latest_endurance_plan = _endurance_plan
                if _endurance_plan.get('available'):
                    fuel_strategy['endurance_plan'] = _endurance_plan
                    if _endurance_plan.get('multi_stop'):
                        fuel_strategy['decision_horizon'] = 'current_stint'
                        fuel_strategy['pit_required'] = bool(
                            _endurance_plan.get('box_this_lap'))
                        fuel_strategy['total_fuel_to_add_l'] = (
                            _endurance_plan.get('total_fuel_to_add_l'))

                # Validate fixed authority before ANY intermediate fuel consumer.
                _authority_total, _authority_reserve = finish_authority_geometry(
                    lapsTot, max(1, int(lap)) if isinstance(lap, (int, float)) else None,
                    _milestone_laps if not _is_time_race else None, _lap_finish_upper,
                    session_race_state_mod.recent_median(clean_fuel_per_lap_hist))
                _early_target_inputs = fixed_target_authority_mod.build_inputs(
                    race_instance_id=_race_facts_snapshot['race_instance_id'],session_num=cur_snum,
                    source_frame_sequence=_source_frame_sequence,
                    session_time_s=_race_facts_snapshot['source_frame']['session_time_s'],
                    current_lap=(int(_wo008_raw_lap) if fixed_target_authority_mod.finite(_wo008_raw_lap) and _wo008_raw_lap==int(_wo008_raw_lap) else None),
                    total_laps=_authority_total,lap_dist_pct=reader.read_float('LapDistPct'),fuel_level_l=fuel,
                    avg_fuel_per_lap_l=session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
                    clean_laps_sampled=len(clean_fuel_per_lap_hist),effective_capacity_l=session_effective_fuel_capacity_l,
                    driver_pit_sequence=driver_pit_sequence,is_lap_race=is_race_session and not _is_time_race,
                    reserve_l=_authority_reserve, multi_stop=None)
                if _driver_target_constraint and not _plan_gate_reason:
                    _early_target_record = plan_lifecycle_mod.active_plan_view(_race_strategy_state)
                    _early_target_verdict = fixed_target_authority_mod.evaluate(_early_target_inputs, _early_target_record.target_lap, frozen_set=_early_target_record.set_fuel_l)
                    if not _early_target_verdict.get('available'):
                        _plan_gate_reason = 'authority_requires_new_decision'
                _fuel_dispatch_result = None
                # ★Build 265 fix A (Codex 差戻し 2 反映・same-frame plan snapshot):
                #   Plan 生成を燃料 P0 判定の手前まで前倒し、同じフレームの同じ入力から
                #   同一 snapshot を組む。従来 strategy_options は本ブロックの後ろで
                #   組まれていたので、燃料が最初に critical になったフレームで
                #   plan がまだ None → authority が「no_plan」で safe-side に倒れ
                #   P0 が発射されていた (＝Monza 35 lap 5 誤発話の原因)。
                #   ここで組んだ候補は authority 判定にだけ使い、outer scope の
                #   strategy_options 初期化・dispatch は既存フロー (line ~4785) に任せる。
                _plan_options_for_authority = strategy_options
                if (_plan_options_for_authority is None
                        and is_race_session and onTrack and not onPit):
                    _authority_crossings = fuel_strategy.get(
                        'estimated_crossings_to_finish')
                    if not isinstance(_authority_crossings, int):
                        _authority_crossings = fuel_strategy.get(
                            'provisional_laps_to_time_expiry')
                    _authority_session_time = reader.read_double('SessionTime')
                    _authority_candidate = strategy_options_mod.build_initial_plans(
                        snapshot_id='authority:%s:%s' % (
                            cur_snum,
                            round(_authority_session_time, 3)
                            if isinstance(_authority_session_time, (int, float))
                            else 'na'),
                        current_lap=int(lap) if isinstance(lap, (int, float)) else -1,
                        fuel_level_l=fuel,
                        avg_fuel_per_lap_l=fuel_strategy.get('avg_fuel_per_lap'),
                        clean_laps_sampled=fuel_strategy.get('measured_laps_sampled',fuel_strategy.get('clean_laps_sampled')),
                        crossings_to_finish=_authority_crossings,
                        reserve_l=fuel_strategy.get('reserve_l', 0.5),
                        effective_capacity_l=session_effective_fuel_capacity_l,
                        lap_dist_pct=reader.read_float('LapDistPct'),
                        amount_reserve_l=fuel_strategy.get('amount_reserve_l'))
                    if _authority_candidate.get('available'):
                        _plan_options_for_authority = _authority_candidate
                # ★Build 266 Phase E フィックス③：それでも None なら、Session Race State に
                #   登録済みのブリーフィングPlanへ最終フォールバックする。「Planが存在するのに
                #   no_active_plan へ落ちる」ことを禁止する、という Codex 指示への直接対応。
                if (_plan_options_for_authority is None
                        and isinstance(_session_race_state.get('active_plan_snapshot'), dict)):
                    _plan_options_for_authority = _session_race_state['active_plan_snapshot']
                # ★WO-005 §3.1：Lifecycle activeが存在するframeでは、P0 fuel authority
                #   はそのactive recordの凍結options projectionだけを実行Planとして読む
                #   ——上のcandidate/session_race_state fallback chainより優先する。
                #   live `strategy_options`はここでは読まない（比較・再提案材料に限定）。
                _authority_active_record = (
                    plan_lifecycle_mod.active_plan_view(_race_strategy_state)
                    if _race_strategy_state is not None else None)
                if _authority_active_record is not None:
                    _plan_options_for_authority = (
                        plan_lifecycle_adapter.legacy_strategy_options_projection(
                            _authority_active_record))
                # ★Build 265 fix A（Codex 差戻し反映・bridge-authoritative contract）:
                #   plan-aware ゲートを director/broadcast より手前に置く。
                #   suppression 時は _publish_or_stage() を呼ばない = director 通過も
                #   予算計上も無し = 全キャラクター (JP/EN/DE/BR) に対して確実に抑止。
                #   fuel_warning_band の dedupe は commit されない (band 状態は前回のまま) ため、
                #   次のframeで再評価される (plan が変わった瞬間に再ゲート)。
                _plan_authority_verdict = None
                if _fuel_eval.get('should_warn') and not onPit and not _plan_gate_reason:
                    _plan_authority_verdict = plan_fuel_authority_mod.evaluate(
                        _fuel_eval, _plan_options_for_authority,
                        current_lap=int(lap) if isinstance(lap, (int, float)) else None,
                        fuel_level_l=fuel,
                        avg_fuel_per_lap_l=avg_fuel_lap,
                        effective_capacity_l=session_effective_fuel_capacity_l,
                        safety_override=False,
                        endurance_plan=_endurance_plan,
                        lap_dist_pct=reader.read_float('LapDistPct'),
                        pit_completed=driver_pit_sequence >= 1)
                    # A small post-stop miss is corrected at the selected
                    # service, not converted into an early P0.  Persist that
                    # correction into every live copy of the selected plan so
                    # the later box call and the driver's dashboard agree.
                    _recommended_set = _plan_authority_verdict.get('recommended_set_fuel_l')
                    _recommended_add = _plan_authority_verdict.get('recommended_add_l')
                    _recommended_plan_id = _plan_authority_verdict.get('plan_id')
                    if (not _driver_target_constraint and isinstance(_recommended_plan_id, str)
                            and isinstance(_recommended_set, int)
                            and isinstance(_recommended_add, (int, float))):
                        # ★WO-005 §4.6：補正はrecommended（live `strategy_options`）
                        #   へだけ保持する。`_session_race_state['active_plan_snapshot']`
                        #   はLifecycle active recordのcompatibility projectionに
                        #   限定するため、独立mutationの対象から外す
                        #   （Plan決定箇所以外からの書込みを作らない）。
                        _top_up_applied = apply_recommended_plan_fuel(
                            (strategy_options,), _recommended_plan_id, _recommended_add,
                            _recommended_set)
                        log('PLAN FUEL TOP-UP: plan=%s add=%.3f set=%s applied=%s'
                            % (_recommended_plan_id, _recommended_add, _recommended_set,
                               _top_up_applied))
                        # ★WO-005 §4.4/§4.6：top-upがpendingと同じPlanのsignatureを
                        #   実際に変えた時は、旧pendingを非recalculation material更新
                        #   として同frameで失効させる——古いfuel値を提示済みのrecordを
                        #   accepted可能状態へ残さない。
                        if (isinstance(pending_strategy_proposal, dict)
                                and pending_strategy_proposal.get('selected_plan')
                                == _recommended_plan_id):
                            _top_up_new_signature = plan_actionable_signature(dict(
                                pending_strategy_proposal,
                                add_fuel_l=round(float(_recommended_add), 3),
                                set_fuel_l=int(_recommended_set)))
                            if _top_up_new_signature != plan_actionable_signature(
                                    pending_strategy_proposal):
                                _superseded_pending_id = pending_strategy_proposal.get(
                                    'decision_id')
                                if (_race_strategy_state is not None
                                        and isinstance(_superseded_pending_id, str)
                                        and _superseded_pending_id
                                        in _race_strategy_state.plan_records):
                                    _race_strategy_state, _supersede_outcome = (
                                        plan_lifecycle_mod.cancel_plan(
                                            _race_strategy_state,
                                            decision_id=_superseded_pending_id,
                                            reason='proposal_superseded_by_material_update'))
                                    log('PLAN LIFECYCLE PROPOSAL SUPERSEDED: '
                                        'reason=proposal_superseded_by_material_update '
                                        'decision_id=%s status=%s'
                                        % (_superseded_pending_id, _supersede_outcome.status))
                                pending_strategy_proposal = None
                                strategy_options_proposal_sent = False
                                strategy_proposal_delivery_state = None
                    log('PLAN FUEL AUTHORITY: '
                        + json.dumps(_plan_authority_verdict, ensure_ascii=False,
                                     separators=(',', ':')))
                _plan_authority_permits = (
                    _plan_authority_verdict is None
                    or _plan_authority_verdict.get('allow_p0_pit_now') is True)
                # ★WO-005 §4.6/P1-11：凍結active fuelがfinish safetyを満たさないと
                #   evaluate()自身が判定した（active plan_idに対して
                #   allow_p0_pit_now=True）時だけ、canonical active decision ID/
                #   revision/source frame/`authority_requires_new_decision`診断に
                #   結合したsafety overrideをこのwarningへ付ける。新給油量・BOX
                #   instruction・active Plan変更は一切含めない——Rendererが同一
                #   warningの検証済みoverrideに限り二段guardを越えるための最小情報。
                _active_fuel_safety_override = None
                if (_authority_active_record is not None
                        and isinstance(_plan_authority_verdict, dict)
                        and _plan_authority_verdict.get('plan_id')
                        == _authority_active_record.selected_plan
                        and _plan_authority_verdict.get('allow_p0_pit_now') is True
                        and _plan_authority_verdict.get('override_reason') is not None):
                    _active_fuel_safety_override = {
                        'decision_id': _authority_active_record.decision_id,
                        'revision': _authority_active_record.revision,
                        # ★WO-005 REVISE 1 R3：この値は「現在のライブフレーム番号」
                        #   （毎フレーム増分し、warning発生フレームと後続frameのtelemetry_live
                        #   送信フレームが一致する保証が無い）ではなく、active recordが
                        #   activateされた時点で固定される`activated_source_frame_sequence`
                        #   （§4.5の登録／置換transactionが書く安定値）を使う。Rendererは
                        #   `telemetry_live.active_plan_activated_source_frame_sequence`
                        #   （同じ安定値）と一意照合できる。
                        'activated_source_frame_sequence': (
                            _authority_active_record.activated_source_frame_sequence),
                        'diagnostic': 'authority_requires_new_decision',
                        'override_reason': _plan_authority_verdict.get('override_reason'),
                    }
                    log('PLAN LIFECYCLE SAFETY OVERRIDE: decision_id=%s revision=%s reason=%s'
                        % (_authority_active_record.decision_id,
                           _authority_active_record.revision,
                           _plan_authority_verdict.get('override_reason')))
                # ★Build 266 Phase E フィックス⑤（旧 Build 265 未接続修正）：ファイナルラップ／
                #   チェッカー確定後は「この周でボックス」「給油設定」の新規発話を一切禁止する。
                #   結果の保存(fuel_strategy自体の計算)は続けてよい、発話だけ止める。
                _strategy_speech_blocked = session_race_state_mod.strategy_speech_blocked(
                    _session_race_state)
                if (_fuel_eval.get('should_warn') and not onPit
                        and _plan_authority_permits and not _strategy_speech_blocked):
                    _fuel_band = _fuel_eval['band']
                    _fuel_margin = _fuel_eval['margin_l']
                    _warning_forecast = (
                        pit_exit_forecast_live
                        if isinstance(pit_exit_forecast_live, dict)
                        and pit_exit_forecast_live.get('available') else {})
                    _warning_likely = _warning_forecast.get('likely') or {}
                    _warning_best = _warning_forecast.get('best') or {}
                    _warning_worst = _warning_forecast.get('worst') or {}
                    _warning_cycle = (((_warning_forecast.get('pit_cycle') or {})
                                       .get('if_pack_stops') or {}).get('likely') or {})
                    _warning_requested_add = fuel_strategy.get('add_fuel_l', 0.0)
                    if (_endurance_plan.get('available')
                            and _endurance_plan.get('multi_stop')):
                        _warning_requested_add = max(
                            0.0, float(session_effective_fuel_capacity_l or 0.0)
                            - float(fuel or 0.0))
                    _warning_max_set = (int(math.floor(session_effective_fuel_capacity_l))
                                        if isinstance(session_effective_fuel_capacity_l, (int, float))
                                        and session_effective_fuel_capacity_l > 0 else None)
                    _warning_set = refuel_setting_l(_warning_requested_add, _warning_max_set)
                    _warning_one_stop_short = (
                        0.0 if _endurance_plan.get('multi_stop') or _warning_set is None else
                        max(0.0, _warning_requested_add - _warning_set))
                    _warning_flags = reader.read_int('SessionFlags') or 0
                    _warning_caution = ('caution'
                                        if (_warning_flags & 0xC000) else 'green')
                    _warning_calibration = pit_loss_calibrator.get_summary(
                        session_track, session_car_model, _warning_caution)
                    _warning_pit_loss = (
                        _warning_calibration.get('observed_loss_median_s')
                        if isinstance(_warning_calibration, dict) else None)
                    _warning_post_stop = (
                        fuel_strategy_mod.project_post_stop_fuel_to_finish(
                            leader_time_to_checkered_s=_timed_final_eval.get(
                                'leader_time_to_checkered_s'),
                            driver_time_to_next_sf_s=_timed_final_eval.get(
                                'driver_time_to_next_sf_s'),
                            driver_avg_lap_s=_driver_avg_lap,
                            pit_loss_s=_warning_pit_loss,
                            avg_fuel_per_lap_l=avg_fuel_lap,
                            effective_capacity_l=session_effective_fuel_capacity_l,
                            reserve_l=_fuel_eval.get('reserve_l', 0.5))
                        if _is_time_race and isinstance(_timed_final_eval, dict)
                        else {'available': False, 'reason': 'not_timed_race'})
                    _fuel_message = (
                        'Fuel margin is under half a liter. Save fuel now.'
                        if _fuel_band == fuel_strategy_mod.TIGHT else
                        ('Fuel short %.1f liters. Pit this lap. Session fuel limit unknown, no set amount.'
                         % abs(_fuel_margin))
                        if _warning_set is None else
                        ('Box this lap. Set %d liters. Splash shortfall %.1f liters.'
                         % (_warning_set, abs(_warning_post_stop.get('margin_l')))
                         if (_warning_post_stop.get('available')
                             and _warning_post_stop.get('splash_required')) else
                         'Box this lap. Set %d liters. No extra splash projected.'
                         % _warning_set
                         if _warning_post_stop.get('available') else
                         ('Fuel short %.1f liters. Maximum setting %d liters; '
                          'one stop is short by %.1f liters.'
                          % (abs(_fuel_margin), _warning_set, _warning_one_stop_short))
                         if _warning_one_stop_short > 0.05 else
                         'Fuel short %.1f liters. Set %d liters; pit this lap.'
                         % (abs(_fuel_margin), _warning_set)))
                    if (_endurance_plan.get('available')
                            and _endurance_plan.get('multi_stop')):
                        _fuel_message = 'Box this lap. Normal fuel stop.'
                    if _plan_gate_reason:
                        # Preserve P0 fuel facts, but never turn observation hold
                        # into a new execution instruction or safety override.
                        _fuel_message = ('Fuel margin is under half a liter. Save fuel now.'
                                         if _fuel_band == fuel_strategy_mod.TIGHT else
                                         'Fuel short %.1f liters. Execution held.' % abs(_fuel_margin))
                        _warning_set = None
                        _active_fuel_safety_override = None
                    _fuel_dispatch_result = _publish_or_stage({
                        **({} if _plan_gate_reason else capacity_unknown_stop_fields(
                            session_effective_fuel_capacity_l, fuel_strategy, lap, fuel,
                            reader.read_float('LapDistPct'))),
                        'type': 'radio',
                        'trigger': 'fuel_strategy_warning',
                        'fuel_band': _fuel_band,
                        'fuel': round(fuel, 1),
                        'margin_l': _fuel_margin,
                        'required_fuel_l': _fuel_eval['required_fuel_l'],
                        'add_fuel_l': fuel_strategy.get('add_fuel_l'),
                        'set_fuel_l': _warning_set,
                        'effective_capacity_l': session_effective_fuel_capacity_l,
                        'one_stop_shortfall_l': round(_warning_one_stop_short, 3),
                        'post_stop_fuel_projection': _warning_post_stop,
                        'execution_hold': _plan_gate_reason,
                        'fact_only': bool(_plan_gate_reason),
                        'safety_override': _active_fuel_safety_override,
                        'endurance_plan': _endurance_plan,
                        'estimated_crossings_to_finish': _milestone_laps,
                        'pit_physical_position': _warning_likely.get('position'),
                        'pit_best_position': _warning_best.get('position'),
                        'pit_worst_position': _warning_worst.get('position'),
                        'pit_cycle_position': _warning_cycle.get('position'),
                        'pit_cycle_pack_count': _warning_cycle.get('pack_car_count'),
                        'message': _fuel_message,
                    })
                elif (_fuel_eval.get('transition') == 'critical_to_safe'
                      and not onPit):
                    # 給油後に「不足」が解消した事実を一度だけ返す。
                    # 計算成功を黙ったままにせず、通常の戦略情報(P3)として安全窓で発話する。
                    # ★Build 266 Phase E：損傷証拠があるのに未だ再計算が完了していない間は
                    #   「ペースを上げていい」を出さない（燃料は安全でも push 可否は別の話）。
                    _push_ok = (session_race_state_mod.push_allowed(_session_race_state)
                                and _fuel_eval['margin_l'] >= FUEL_PUSH_MIN_MARGIN_L)
                    fuel_push_authorized = _push_ok
                    fuel_margin_hold_announced = False
                    _safe_msg = (
                        ('Fuel is good. %.1f liters margin to finish.'
                         % _fuel_eval['margin_l'])
                        if _push_ok else
                        ('Fuel margin is fine, %.1f liters. Push is on hold pending damage '
                         'assessment.' % _fuel_eval['margin_l']))
                    _fuel_dispatch_result = _publish_or_stage({
                        'type': 'radio',
                        'trigger': 'fuel_strategy_safe',
                        'margin_l': _fuel_eval['margin_l'],
                        'required_fuel_l': _fuel_eval['required_fuel_l'],
                        'estimated_crossings_to_finish': _milestone_laps,
                        'push_allowed': _push_ok,
                        'message': _safe_msg,
                    })
                elif (fuel_push_authorized and not onPit
                      and _fuel_eval.get('band') == fuel_strategy_mod.SAFE
                      and _fuel_eval.get('margin_l', 0) < FUEL_PUSH_MIN_MARGIN_L
                      and not fuel_margin_hold_announced):
                    # 余裕が安全帯のまま縮んだ場合でも、プッシュ許可は取り消す。
                    # 0.8〜0.9 Lを「ペースを上げていい」とは扱わない。
                    _fuel_dispatch_result = _publish_or_stage({
                        'type': 'radio',
                        'trigger': 'fuel_margin_hold',
                        'margin_l': _fuel_eval['margin_l'],
                        'push_allowed': False,
                        'message': 'Fuel margin revised down. Hold pace.',
                    })
                    if _fuel_dispatch_result is True or _fuel_dispatch_result == 'DISPATCHED':
                        fuel_margin_hold_announced = True
                    fuel_push_authorized = False
                fuel_warning_band = (
                    fuel_strategy_mod.commit_band_after_dispatch(
                        fuel_warning_band, _fuel_eval,
                        _fuel_dispatch_result))
                fuel_strategy_warned = (
                    fuel_warning_band
                    in (fuel_strategy_mod.TIGHT,
                        fuel_strategy_mod.CRITICAL))
                _fuel_dispatch_display = _fuel_dispatch_result
                if (_fuel_dispatch_display is None
                        and _plan_authority_verdict is not None
                        and not _plan_authority_verdict.get('allow_p0_pit_now')):
                    _fuel_dispatch_display = 'SUPPRESSED_BY_PLAN_AUTHORITY'
                if _fuel_dispatch_display is None and _strategy_speech_blocked:
                    _fuel_dispatch_display = 'BLOCKED_BY_FINAL_LAP_OR_CHECKER'
                log("FUEL BAND DIAG lap=%s fuel=%.2f avg=%.3f crossings=%s "
                    "required=%s marginL=%s band=%s prev=%s transition=%s "
                    "warn=%s dispatch=%s reason=%s clean=%s"
                    % (
                        lap, fuel, avg_fuel_lap, _milestone_laps,
                        _fuel_eval.get('required_fuel_l'),
                        _fuel_eval.get('margin_l'),
                        _fuel_eval.get('band'),
                        _fuel_eval.get('previous_band'),
                        _fuel_eval.get('transition'),
                        _fuel_eval.get('should_warn'),
                        _fuel_dispatch_display,
                        _fuel_eval.get('reason'),
                        len(fuel_per_lap_hist)))

        if lap_time_changed and onTrack:
            t = fmt_radio(lapTime)
            if t:
                is_session_best = (session_best is None or lapTime < session_best)
                is_personal_best = (personal_best is None or lapTime < personal_best)

                # ★Build 265 Codex 差戻し 3：クリーン周判定（有効性証拠）。
                #   有効なクリーン周 = incident 0 かつ pit road 未通過 かつ off-track 未検出。
                #   `Every clean lap` / `Every 2 laps` はこの証拠だけで判定される。
                # ★Codex限定レビュー P1(#3b)：この判定は上の燃費履歴ブロックで既に確定
                #   させている（`_lap_valid_clean` / `_incidents_this_lap`）。同じ周に
                #   二つの定義が並存しないよう、ここでは再計算せず同じ値を共有する。
                #   入力（_lap_had_pit_road / _lap_had_off_track / _lap_start_incidents）は
                #   本フレームのこの区間では変化しない（resetは下の周回切替時）。
                if _lap_valid_clean:
                    _clean_lap_candidate_count += 1
                _clean_lap_evidence = {
                    'lap_number': int(lap) if isinstance(lap, (int, float)) else None,
                    'lap_valid_clean': _lap_valid_clean,
                    'incidents_this_lap': _incidents_this_lap,
                    'pit_in_this_lap': bool(_lap_had_pit_road),
                    'pit_out_this_lap': bool(_lap_had_pit_road_prev),
                    'off_track_this_lap': bool(_lap_had_off_track),
                    'clean_lap_candidate_count': _clean_lap_candidate_count,
                }

                if is_personal_best:
                    if personal_best is not None:
                        diff = personal_best - lapTime
                        # ★★2026-07-20 判断層→確定コールへ（Yuji「自己ベストを出した時にコールが
                        #   なかったのが、ちょっとテンションが上がらなかった」）。
                        #   判断層に預けた項目は繰り返し沈黙する（ディレクターは通過しているのに発話0）。
                        #   ベスト更新は"祝う瞬間"であり、黙る判断を許す種類のものではない。
                        #   機械音を避けるため言い回しは複数から回す。
                        _bl = ['Personal best. ', 'That\'s your best. ', 'New best. ', 'Best of the day. ']
                        _publish_or_stage({'type': 'radio', 'trigger': 'personal_best',
                            'time': t, 'time_seconds': round(lapTime, 3),
                            'diff': round(diff, 2),
                            'message': _bl[int(time.time()) % len(_bl)] + t + '.',
                            **_clean_lap_evidence})
                    else:
                        _publish_or_stage({'type': 'radio', 'trigger': 'first_lap', 'time': t,
                            'time_seconds': round(lapTime, 3),
                            'message': t + '. Baseline lap.',
                            **_clean_lap_evidence})
                    personal_best = lapTime
                    session_best = lapTime

                elif is_session_best:
                    _publish_or_stage({'type': 'radio', 'trigger': 'session_best', 'time': t,
                        'time_seconds': round(lapTime, 3),
                        'message': 'Session best. ' + t + '.',
                        **_clean_lap_evidence})
                    session_best = lapTime

                else:
                    diff = lapTime - session_best
                    # ★Build 265 Codex 差戻し 4：クリーン周ごとに決定論的 `lap_time` radio
                    #   候補を1度だけ発行する。renderer の Lap Readout policy
                    #   (`Every clean lap` / `Every 2 laps`) はこの radio を数える。
                    #   dirty 周 (incident / pit_in / pit_out / off_track) では発行しない
                    #   ため、clean_lap_candidate_count はここでも一致する。
                    if _lap_valid_clean:
                        _publish_or_stage({'type': 'radio', 'trigger': 'lap_time', 'time': t,
                            'time_seconds': round(lapTime, 3),
                            'diff': round(diff, 2),
                            'message': t + '.',
                            **_clean_lap_evidence})
                    # ── ペース推移の生データ蓄積（AI文脈判断用・直近8周）──
                    lap_delta_hist.append(round(diff, 2))
                    if len(lap_delta_hist) > 8:
                        lap_delta_hist.pop(0)

                    # ── ペース向上パターン（2026/7/5追加・Yuji発案）──
                    # 直近3周平均 vs その前3周平均で、はっきり速くなってる時だけ声をかける対象にする
                    # （1周だけの偶然でなく、本当に上げてきてるかを均して判定）。
                    # ここも固定の褒め言葉でなく、文脈込みでClaudeに「褒める価値があるか」判断させる。
                    # ★★2026-07-19 タイム読み上げの全面再設計（Yuji・F1TVを見ての判断）★★
                    #   旧：0.3〜1.0秒落ちの"全周"で lap_time が発火＝毎周かならず何か喋る機械。
                    #       まーぼー(Indy)「毎回言われると結構うるさい」／Yuji「F1でも読み上げは要らない」。
                    #   新：毎周の読み上げ(lap_time/lap_slow/lap_consistent)を全廃し、
                    #       ①3周平均 vs その前3周平均で"本物の傾向"が出た時だけ pace_check(LLM判断)
                    #       ②単発の大きなタイムロス(ミス/トラブル)は"尋ねる"側に回る
                    #       ③ベスト更新は言う(上の best_lap)
                    #   → 「読み上げ機」から「気づいて聞いてくるエンジニア」へ。
                    _paced = False
                    if len(lap_delta_hist) >= 6 and (lap - pace_check_last_lap) >= 3:
                        recent3 = sum(lap_delta_hist[-3:]) / 3
                        prev3 = sum(lap_delta_hist[-6:-3]) / 3
                        _dir = None
                        if prev3 - recent3 >= 0.3:      # 3周平均で0.3秒以上速い＝本物の向上
                            _dir = 'improving'
                        elif recent3 - prev3 >= 0.3:    # 3周平均で0.3秒以上遅い＝本物の劣化
                            _dir = 'degrading'          # (旧「2周連続スロー」より誤検知に強い)
                        if _dir:
                            _paced = True
                            pace_check_last_lap = lap
                            _publish_or_stage({'type': 'pace_check', 'direction': _dir,
                                'recent_deltas': lap_delta_hist[:],
                                'pos': pos, 'class_pos': class_pos,
                                'gap_ahead': round(nearest_ahead_gap, 2) if nearest_ahead_gap is not None else None,
                                'gap_behind': round(nearest_behind_gap, 2) if nearest_behind_gap is not None else None,
                                'fuel_strategy': fuel_strategy,
                            })

                    # ②単発の大きなタイムロス＝ミスかトラブル。データで気づけるので"尋ねる"
                    #   （Yuji「ミスしたりタイムロスした際はデータ来てるんだよね？それ尋ねてもいい」）。
                    #   直近4周の平均より1.5秒以上落ちた1周だけを拾う（傾向劣化とは別物）。
                    if not _paced:
                        _prev = lap_delta_hist[:-1][-4:]
                        if _prev:
                            _typ = sum(_prev) / len(_prev)
                            if (diff - _typ) >= 1.5 and _judge_llm_gate('time_loss', judge_llm_call_times, time.time(), judge_llm_skip_log_last):
                                _publish_or_stage({'type': 'judge_call', 'kind': 'time_loss',
                                    'lost': round(diff - _typ, 1), 'time': t})

                last_lap_time = lapTime
                # ★Build 265 Codex 差戻し 3：クリーン周状態を次の周のためにロールオーバー。
                _lap_had_pit_road_prev = _lap_had_pit_road
                _lap_had_pit_road = False
                _lap_had_off_track = False
                _off_track_sample_streak = 0
                if isinstance(incidents, int):
                    _lap_start_incidents = incidents
                # ── セッションサマリー用にラップデータを積算 ──
                lap_record = {
                    'lap': lap,
                    'time': round(lapTime, 3),
                    'class_pos': class_pos,
                    'pb': is_personal_best,
                    'strict_clean':_lap_valid_clean,
                    'completed_lap':_car_idx_lap_completed if type(_car_idx_lap_completed) is int and _car_idx_lap_completed>=0 else None,
                    'completed_lap_source':'CarIdxLapCompleted_at_time_sample',
                    'fuel': round(fuel, 2) if fuel is not None and isinstance(fuel, (int, float)) and math.isfinite(fuel) else None,
                }
                if lap_sector_times:
                    lap_record['sectors'] = [round(s, 2) for s in lap_sector_times]
                # Team-car telemetry continues while another driver is in the
                # car. PITWALL supports the configured user only, so teammate
                # laps must not enter the user's summary/readiness evidence.
                if _driver_activity_local == driver_activity_mod.ACTIVE:
                    session_laps.append(lap_record)
                elif (_driver_activity_local == driver_activity_mod.FINISHED and not summary_sent and _pending_summary is None):
                    session_laps.append(lap_record)

                # ── チェッカー後、自分がこのラップ(S/Fライン通過)を終えた＝本当の完走タイミング ──
                # checkered_pendingは上で「セッション全体がチェッカーになった」時に立てたフラグ。
                # ここは自分のLapLastLapTimeが更新された瞬間＝自分が実際にS/Fラインを通過した瞬間なので、
                # リーダー基準でなく自分基準の完走判定になる。
                # ★v3 Codex P0-4：checkered 経路のインライン summary broadcast は削除。
                #   session_summary の pending 化＋再試行は上の共通ループ (B)(C) に統合。
                #   ここでは checkered_pending フラグが立ってればループが拾って送る。
                pass  # summary はループが処理

        # ── ローリングスタート中：前走車ギャップが7秒超なら5秒ごとにコール ──
        if in_formation and player_car_idx >= 0:
            car_est_times_roll = reader.read_float_array('CarIdxEstTime', 64)
            if car_est_times_roll and player_car_idx < len(car_est_times_roll):
                player_t = car_est_times_roll[player_car_idx]
                best_ahead = None  # 同クラスで最も近い前方車のギャップ
                _roll_pct = reader.read_float_array('CarIdxLapDistPct', 64)
                # ★2026-07-21 Codex指示R2：同クラス判定はclass_map.evaluate_class_map経由でfail-closed。
                #   旧実装は car_class_map.get(idx2,-1) != player_class_id で、両者ともClassID不明(-1)の
                #   時に「同クラス」と誤判定する穴があった。
                _active_roll = set(i for i, et in enumerate(car_est_times_roll) if et and et > 0)
                _same_class_roll = class_map.evaluate_class_map(
                    _active_roll, player_car_idx, car_class_map)['same_class_car_idxs'] or set()
                for idx2, et2 in enumerate(car_est_times_roll):
                    if idx2 == player_car_idx or et2 <= 0:
                        continue
                    if idx2 not in _same_class_roll:
                        continue
                    d2 = relative_gap_mod.relative_gap_s(   # 316：判定と発話は相対秒差。無ければ数えない
                        player_car_idx, idx2, car_est_times_roll, _roll_pct, car_class_est_map)
                    if d2 is not None and -30 < d2 < 0:    # 前方30秒以内
                        gap = abs(d2)
                        if best_ahead is None or gap < best_ahead:
                            best_ahead = gap
                now_r = time.time()
                if (best_ahead is not None and best_ahead > 7.0 and
                        now_r - rolling_gap_warned_time > 5.0):
                    _publish_or_stage({'type': 'radio', 'trigger': 'rolling_gap',
                        'gap': round(best_ahead, 1),
                        'message': 'Gap ' + str(round(best_ahead, 1)) + '. Reel them in.'})
                    rolling_gap_warned_time = now_r

        # ── インシデント検知（コースオフ/接触/クラッシュ） ──────────────
        if incidents is not None:
            if prev_incidents is not None and incidents > prev_incidents:
                delta = incidents - prev_incidents
                now = time.time()
                incident_times = [t for t in incident_times if now - t < 90]
                incident_times.append(now)
                recent = len(incident_times)
                if recent >= 3:
                    msg = random.choice([
                        'Too many incidents. Calm down. Forget position — just finish.',
                        'That is enough. Reset your head. Clean laps to the flag.',
                        'Stop the risks now. Bring this car home in one piece.'])
                    _publish_or_stage({'type': 'radio', 'trigger': 'incident', 'delta': delta, 'recent': recent,
                        'message': msg})
                elif delta >= 4:
                    # 大クラッシュ＝まず身体を気遣う「Are you OK?」を最優先で。ダイレクトドライブの
                    # 強力なモーターはクラッシュ時にハンドルを持っていき、手首の捻挫/怪我が実際に起きる。
                    # 順位やレース運びより先に、ドライバーの安否を確認するのが本物のエンジニア(Yuji方針)。
                    _publish_or_stage({'type': 'radio', 'trigger': 'crash_check', 'delta': delta, 'recent': recent,
                        'message': 'Are you okay? Any injury to your hands? Can the car still drive? If not, take the tow back and we will regroup from there.'})
                    # ★2026-07-24 post_contact_ok 監視開始（Yuji方針）：
                    #   5秒間の観察窓を開き、Speed>30km/h を維持できたら Pattern B（走行継続）と判定して
                    #   「アライメント影響ある？」の第二声を出す。途中で減速したら Pattern A（停止）と判定して黙る。
                    _pcs_now = reader.read_double('SessionTime')
                    if _pcs_now is not None:
                        post_contact_watch_start = _pcs_now
                        post_contact_speed_ok = True
                elif delta >= 2:
                    msg = random.choice([
                        'Watch it. Bring it back.',
                        'Incident. Collect yourself.',
                        'Easy. Settle it down.'])
                    _publish_or_stage({'type': 'radio', 'trigger': 'incident', 'delta': delta, 'recent': recent,
                        'message': msg})
                # delta==1（コースオフ）は基本黙る。連発時のみ上のrecent>=3で拾う
            prev_incidents = incidents

        # ★2026-07-24 towing 完全削除（Yuji方針）──
        # 走行できてないのに Luna が「トーイング中」と話しかけるのは奇妙、かつ
        # 実観察で走行継続中でも tow_time が一瞬>0になり誤発話するケースが起きていた。
        # 牽引中はドライバー側から自然に会話が始まる（「あー、やっちゃった」）＝AIは黙る設計。
        # tow_active フラグと PlayerCarTowTime 読み取りごと廃止。post_contact_ok に責務移管。

        # ── post_contact_ok（2026-07-24 Yuji設計）──
        # crash_check 発火から5秒の観察窓。判定ロジックはevaluate_post_contact_watch()に切り出し済み
        # （単体テスト対応）。ここは本番の"読み取り→評価→broadcast"の配線のみ。
        if post_contact_watch_start is not None:
            _pcs_now = reader.read_double('SessionTime')
            _pcs_spd = reader.read_float('Speed')
            _pcs_fire, post_contact_watch_start, post_contact_speed_ok = evaluate_post_contact_watch(
                post_contact_watch_start, post_contact_speed_ok, _pcs_now, _pcs_spd)
            if _pcs_fire:
                _publish_or_stage({'type': 'radio', 'trigger': 'post_contact_ok',
                    'message': 'Still driving? Alignment or handling — any effect?'})

        # ── ダメージレポート（2026-07-12マーボー要望：損傷度合い・走行継続可否を知りたい）──
        # crash_checkは「大丈夫か・車は動くか」という安否確認の問いかけであって実データではない。
        # ここではdamage_s(=PitRepairLeft+PitOptRepairLeft、義務+任意修理の残り秒)の増分を見て、
        # 実際に損傷が発生した時だけ1回報告する。義務修理あり=要ピットの本物の損傷、
        # 義務修理なしで任意修理のみ=見た目だけの軽微な損傷、と区別して伝える。
        # ※IRSDKに「どのパーツが脱落したか」を示す変数は無いため、部品単位の特定はできない
        #   （修理所要秒からの重大度推定のみ）。
        if damage_s > prev_damage_s + 0.5:
            mandatory = (repair_mand or 0) > 0
            if mandatory:
                dmg_msg = ('Damage confirmed — mandatory repair, about ' +
                    str(round(repair_mand)) + ' seconds. Box next lap.')
            else:
                dmg_msg = 'If it does not affect performance, keep going. Watch the state, but let us avoid another incident.'
            if _plan_closed_identity != _plan_identity:
                _publish_or_stage({'type': 'radio', 'trigger': 'damage_report', 'mandatory': mandatory,
                    'repair_mand': round(repair_mand or 0, 1), 'repair_opt': round(repair_opt or 0, 1),
                    'message': dmg_msg})
            # ★Build 266 Phase E：SDK確定の損傷証拠を Session Race State へ記録する。
            #   `record_damage_observation` は最初の検出周を永久に保持し、後続の増分は
            #   累計だけ更新する（初検出の事実を消さない）。
            _session_race_state = session_race_state_mod.record_damage_observation(
                _session_race_state,
                mandatory_repair_s=repair_mand or 0.0, optional_repair_s=repair_opt or 0.0,
                damage_s=damage_s, lap=int(lap) if isinstance(lap, (int, float)) else None,
                session_time_s=reader.read_double('SessionTime'),
                incident_delta=(incidents - _prev_incidents_for_damage) if (
                    isinstance(incidents, int) and isinstance(_prev_incidents_for_damage, int)) else None,
                on_pit_road=bool(onPit))
            _session_race_state = session_race_state_mod.invalidate_assumptions(
                _session_race_state, 'damage_observation')
            log('SESSION RACE STATE damage_observation: ' + json.dumps(
                _session_race_state['damage_state']['damage_observation'],
                ensure_ascii=False, separators=(',', ':')))
            # ★Build 266 Phase E トリガー③：修理秒数の新規検出でも再計算する。
            #   damage_observation は上で record 済みなので、fuel/pace の基準値は変えず、
            #   前提無効化の事実だけを反映して"保守側の一文"を出せるようにする。
            if session_race_state_mod.should_recalculate(
                    _session_race_state, 'repair_detected_or_opt_not_taken',
                    dedupe_key='lap%s' % (int(lap) if isinstance(lap, (int, float)) else 'na')):
                _pending_recalculations = queue_recalculation(
                    _pending_recalculations,
                    reason='repair_detected_or_opt_not_taken',
                    dedupe_key='lap%s' % (int(lap) if isinstance(lap, (int, float)) else 'na'),
                    driver_message='Damage confirmed. Standard pace assumption is on hold.')
        prev_damage_s = damage_s
        _prev_incidents_for_damage = incidents if isinstance(incidents, int) else _prev_incidents_for_damage

        # ★Build 266 Phase E：ドライバー申告（会話STT経由）の損傷報告を消費する。
        #   SDK確定と混同しないよう source='driver_report' を必ず付ける
        #   （session_race_state.record_driver_reported_damage が保証）。
        # ★2026-09-11 Codex差戻し（P1）：話題の一致(parse_driver_reported_damage)
        #   だけで記録すると、疑問「無くしてる？これ？」や否定「壊れてない」まで
        #   肯定の損傷申告として扱い、Plan前提を無効化してしまう。
        #   classify_damage_assertion_role で発話の役割を判定し、
        #   'assertion'（断定申告）の時だけ記録・再計算をトリガーする。
        for _dmg_text in _consume_driver_damage_reports():
            _dmg_category = session_race_state_mod.parse_driver_reported_damage(_dmg_text)
            if not _dmg_category:
                log('DRIVER DAMAGE REPORT unclassified (no known phrase matched): ' + _dmg_text)
                continue
            _dmg_role = session_race_state_mod.classify_damage_assertion_role(_dmg_text)
            if _dmg_role != 'assertion':
                log('DRIVER DAMAGE REPORT not an assertion (role=%s, category=%s): %s'
                    % (_dmg_role, _dmg_category, _dmg_text))
                continue
            _session_race_state = session_race_state_mod.record_driver_reported_damage(
                _session_race_state, category=_dmg_category, raw_text=_dmg_text,
                lap=int(lap) if isinstance(lap, (int, float)) else None,
                session_time_s=reader.read_double('SessionTime'))
            _session_race_state = session_race_state_mod.invalidate_assumptions(
                _session_race_state, 'driver_reported_damage:%s' % _dmg_category)
            log('SESSION RACE STATE driver_reported_damage: category=%s text=%s'
                % (_dmg_category, _dmg_text))
            # ★Build 266 Phase E トリガー②：申告ごとに一度だけ再計算する。同じ申告カテゴリの
            #   同一ラップでの重複は抑止するが、新しい申告(別カテゴリ or 別ラップ)は必ず通す。
            _dmg_dedupe = '%s@lap%s' % (
                _dmg_category, int(lap) if isinstance(lap, (int, float)) else 'na')
            if session_race_state_mod.should_recalculate(
                    _session_race_state, 'driver_reported_damage', dedupe_key=_dmg_dedupe):
                # ★Codex差戻し#2：申告は即座に state へ入るが、Plan再計算と無線は
                #   フレーム後半で最新の権威データを入力してから出す。
                #   無線が「前提を外した」と言う時、その裏でPlanが実際に組み直されている
                #   ことを保証するため、発話も再計算と同じ場所へ移した。
                _pending_recalculations = queue_recalculation(
                    _pending_recalculations, reason='driver_reported_damage',
                    dedupe_key=_dmg_dedupe,
                    driver_message=(
                        'Driver-reported %s. Standard pace assumption is on hold. '
                        'Fuel will update from the next valid laps.' % _dmg_category),
                    broadcast_payload={'type': 'radio', 'trigger': 'strategy_recalculation',
                        'reason': 'driver_reported_damage', 'category': _dmg_category})

        # Position change（クラス内順位ベース。レースセッション＆コース走行中のみ。
        #   グリッド整列中(OnTrack:False)は順位がシャッフルするので黙る）
        # A pit visit reorders the whole class.  Those transient positions are
        # not overtakes: stay silent while on pit road and while a conditional
        # pit-cycle forecast is still blending toward its observable outcome.
        _pit_cycle_blending = bool(pit_cycle_tracker.status())
        if (is_race_session and lifecycle_state == race_lifecycle.RACING
                and onTrack and not onPit and not _pit_cycle_blending
                and class_pos is not None and prev['class_pos'] is not None
                and class_pos != prev['class_pos']):
            gained = prev['class_pos'] - class_pos
            if gained > 0:
                _pu_msg = random.choice(['P' + str(class_pos) + '.', 'Up to P' + str(class_pos) + '.',
                    'Position gained. P' + str(class_pos) + '.'])
                _publish_or_stage({'type': 'radio', 'trigger': 'position_up', 'pos': class_pos, 'message': _pu_msg})
            else:
                _pd_msg = random.choice(['P' + str(class_pos) + '. Lost one.', 'P' + str(class_pos) + '. He got you — still reachable.',
                    'Down to P' + str(class_pos) + '. You\'re fine, pace is there.'])
                _publish_or_stage({'type': 'radio', 'trigger': 'position_down', 'pos': class_pos, 'message': _pd_msg})

        # ★2026-07-20 順位コールの連発対策（実走で16秒に5回＝ピットアウト直後の順位激変）。
        #   ドライバーは前レースでも「そういうのはいらない」と明言。1周に1回までに制限し、
        #   ピット退出直後の順位が定まらない30秒は黙る。
        # Fuel warning
        # ※実際にトラック走行中＆燃料が有効な数値の時だけ警告する。
        #   ガレージ/ピット/セッション開始直後は燃料0やデータ未取得で誤発火するため除外。
        # ★2026-07-20 Yuji指摘「残り5Lでセーブと言われたが、周回数的に確実に持つ場面だった。
        #   燃料セーブのコールは本当に必要な時だけ」→ 残量の絶対値だけで鳴らすのをやめ、
        #   残り周回が分かっていて足りるなら黙る。残り周回が不明な時だけ従来通り"本当に危ない量"で鳴らす。
        _fuel_ok_to_finish = False
        try:
            _fs = fuel_strategy if isinstance(fuel_strategy, dict) else {}
            _rem = _fs.get('laps_remaining_est')
            _lft = _fs.get('laps_of_fuel_left')
            if _rem is not None and _lft is not None:
                _fuel_ok_to_finish = (_lft >= _rem)   # 完走できる見込み＝セーブを促す必要がない
        except Exception:
            pass
        # ★2026-09-02：チェッカー後・完走後は燃料警告を出さない。
        #   9/2 Le Mans 実走で、終了直前に「燃料残り5リットル。この周でピット」と発話した。
        #   もう入るピットは無く、ドライバーには意味の無い指示になる。
        #   `_fuel_dispatch_display = 'BLOCKED_BY_FINAL_LAP_OR_CHECKER'` と同じ考えを
        #   この経路へも適用する（そちらは帯域警告だけを止めていた）。
        _race_over = bool(
            checkered_pending
            or cur_ss in (5, 6)                             # 5=checkered, 6=cooldown
            or lifecycle_state in ('PLAYER_FINISHED', 'DEBRIEF')
            or _driver_activity_local == driver_activity_mod.FINISHED)
        if driver_state == 'track' and fuel is not None and 0.5 < fuel < 5 \
                and not _fuel_ok_to_finish and not _race_over \
                and (prev['fuel'] is None or prev['fuel'] >= 5):
            _fuel_margin_l = _fs.get('margin_l')
            _fuel_pit_required = bool(_fs.get('pit_required')) or (
                isinstance(_fuel_margin_l, (int, float)) and _fuel_margin_l < 0)
            _publish_or_stage({'type': 'radio', 'trigger': 'fuel_warning', 'fuel': round(fuel, 1),
                **({} if _plan_gate_reason else capacity_unknown_stop_fields(
                    session_effective_fuel_capacity_l, _fs, lap, fuel, reader.read_float('LapDistPct'))),
                'pit_required': _fuel_pit_required and not _plan_gate_reason,
                'execution_hold': _plan_gate_reason, 'fact_only': bool(_plan_gate_reason),
                'set_fuel_l': None, 'safety_override': None,
                'margin_l': _fuel_margin_l,
                'message': (
                    'Fuel ' + str(round(fuel, 1)) + '. Execution held.'
                    if _plan_gate_reason else
                    'Fuel ' + str(round(fuel, 1)) + '. Box this lap.'
                    if _fuel_pit_required
                    else 'Fuel ' + str(round(fuel, 1)) + '. Save mode now.')})

        # Tyre temps: 自動警告は無効化（読んでる変数がカーカス温度で不正確。較正後に復活予定）
        # データ自体は将来デブリーフで参照可能にする

        # 旧'final_lap'トリガー（lap==lapsTot）は削除済み。
        # Final Lap / Last 5-3-1 は上の final_lap モジュールだけを真実源とする。

        # ── セッションサマリー：チェッカーは「見えた」だけ記録し、送信は自分の完走まで待つ ──
        # SessionState 5=Checkered/6=Cooldownはセッション全体で共有される値——リーダーがチェッカーを
        # 受けた瞬間、まだ走行中の自分も含めて全員が同時にこの状態になる(2026-07-05実走+2026-07-13
        # 再指摘・Yuji確認)。ここで即送信すると自分がまだ周回/半周残っていてもデブリーフに切り替わる。
        # フラグだけ立てて、実際の送信は下のlap_time_changedブロック（＝自分がS/Fラインを実際に
        # 通過した瞬間）まで待つ。レースセッションのみ対象（予選/練習は対象外＝上のガレージ帰還時の
        # 別ルートでサマリーのみ送信、デブリーフ誘導はis_raceフラグでクライアント側が判断する）。
        if is_race_session and cur_ss in (5, 6) and not summary_sent:
            checkered_pending = True

        # ── ⑥ ピットリミッター解除コール（新規・2026-07-14 Yuji要望）──────────────
        # ピットアウトでスピード制限解除ライン(=リミッターが切れる瞬間)に「リミッターオフ」を知らせる。
        # EngineWarningsのpitSpeedLimiterビット(0x10)がON→OFFに落ちた瞬間が実際の解除タイミングで、
        # OnPitRoad判定より正確。ビットが取れない環境でも下のピットアウト転移でフォールバック発火する。
        # ★2026-07-24 誤発火ガード：ボックス出発直後にリミッタービットが一瞬OFFになる誤検知
        #   （7/23実走 20:22:04: LapDistPct=0.0326・Speed=2.8m/s(10km/h)で「リミッターオフ」が誤発火）
        #   を防ぐため、Speed>8.33m/s(=30km/h)を必須条件にする。正常発火は約20m/s(72km/h)なので影響なし。
        engine_warnings = reader.read_int('EngineWarnings')
        limiter_on = bool(engine_warnings & 0x10) if engine_warnings is not None else False
        _spd_limit = reader.read_float('Speed')
        _spd_ok    = (_spd_limit is not None and _spd_limit > 8.33)   # 30 km/h ゲート
        # ★八木さん実走ログ 7-4：この経路からは発話しない。リミッタービットは
        #   ボックス出発直後に一瞬落ちることがあり、退出フォールバックと二重に鳴る。
        #   ビットは診断としてのみ記録し、発話は OnPitRoad true→false だけに任せる。
        if prev_limiter_on and not limiter_on and onTrack and _spd_ok:
            log('LIMITER BIT DIAG: limiter released (speech is owned by the pit-exit edge)')
        prev_limiter_on = limiter_on

        # 確定したピット訪問だけが再武装できる。ちらつきでは再武装しない。
        if onPit:
            _sess_now = reader.read_double('SessionTime')
            if isinstance(_sess_now, (int, float)) and isinstance(prev.get('_sess_t'), (int, float)):
                _onpit_dwell_s += max(0.0, _sess_now - prev['_sess_t'])
            if (_onpit_dwell_s >= LIMITER_OFF_MIN_PIT_DWELL_S
                    and not _limiter_cycle_armed):
                limiter_off_announced_stop = False
                _limiter_cycle_armed = True
        else:
            _onpit_dwell_s = 0.0
            _limiter_cycle_armed = False
        prev['_sess_t'] = reader.read_double('SessionTime')

        # ★Build 266 Codex差戻し#1：任意修理秒の「最大観測値」と「初検出時刻」を、
        #   ピット進入時の一点ではなく、走行中もピット中も毎フレーム更新する。
        #   record_optional_repair_observation は冪等（同値・より小さい値では state を
        #   作り替えない）ので、ここから無条件に呼んでよい。ライブ値が 0.0 へ戻っても
        #   最大値は下がらない＝「見えた」という事実がピットアウトで消えない。
        if isinstance(repair_opt, (int, float)) and repair_opt > 0:
            _srs_before_opt = _session_race_state
            _session_race_state = session_race_state_mod.record_optional_repair_observation(
                _session_race_state,
                optional_repair_s=repair_opt,
                lap=int(lap) if isinstance(lap, (int, float)) else None,
                session_time_s=reader.read_double('SessionTime'),
                on_pit_road=bool(onPit))
            if _session_race_state is not _srs_before_opt:
                log('SESSION RACE STATE optional_repair_observed: max=%.1fs on_pit_road=%s lap=%s'
                    % (session_race_state_mod.optional_repair_observed_max(_session_race_state),
                       bool(onPit), lap))
        # ピット訪問中の実消費秒を正しく出すため、damage_s の最大値もピット中は更新する。
        # （進入後にボックス内で接触すると damage_s は進入時より増える。進入時の値を
        #   基準にすると実消費秒が負になり max(0.0, ...) で 0 に潰れてしまう。）
        if onPit:
            if isinstance(repair_opt, (int, float)):
                _pit_repair_opt_observed_max = max(_pit_repair_opt_observed_max or 0.0, repair_opt)
            if isinstance(damage_s, (int, float)):
                _pit_damage_s_max = max(_pit_damage_s_max or 0.0, damage_s)
            # ★Codex限定レビュー P1(#1)：任意修理を"実施した"か"取り消して出た"かは、
            #   退出時の残秒が0であることでは区別できない（両方0になる）。実施の唯一の
            #   証拠は「実時間に沿って減り続けたこと」。1フレームごとの減少が経過秒で
            #   説明できる時だけサービス消化として積む。
            _pit_service_tracker = session_race_state_mod.observe_pit_repair_frame(
                _pit_service_tracker,
                optional_repair_s=repair_opt,
                session_time_s=reader.read_double('SessionTime'))

        # Pit in/out
        # Build 246: PlayerTrackSurface 3→2 はピット出口側でも発生する（Road America実走）。
        # 入口を一意に示さないため、これ単独で limiter-on を発話しない。
        # limiter-on は下の authoritative な OnPitRoad False→True だけで発話する。
        _pit_surface_now = reader.read_int('PlayerTrackSurface')
        _pit_surface_prev = prev.get('_psurf')
        _spd_pit = reader.read_float('Speed')
        _pit_entry_speed_ok = (_spd_pit is not None and _spd_pit > 5.0)
        if _pit_surface_prev == 2 and _pit_surface_now == 3 and not onPit:
            pit_entry_announced_stop = False

        # ★2026-07-24 pit_entry 誤発火対策（Yuji方針）:
        #   (1) 従来 `not prev['onPit']` は None→True（起動時spawn）でも発火して "ピットインだな" 誤爆。
        #       `prev['onPit'] is False` に変更＝genuine False→True 遷移だけを許可。
        #   (2) ボックス出発直後の onPit=True 継続中に一瞬 False→True が起きる場合の保険で
        #       Speed>5m/s（≒18km/h以上）を"発話"の必須条件にする（7/23 Marboログ Speed=0.2 誤発火の根絶）。
        #       ★2026-07-24 Codex P1：Speedガードは"radio broadcast"だけに適用。
        #       状態更新（pit_enter_time / pit_enter_pos / limiter_off_announced_stop の再武装）は
        #       低速の正規ピット進入（ダメージで這うように入るケース等）でも必ず走らせる。
        #       これを忘れると limiter_off_announced_stopがTrueのまま次ストップに持ち越し＝リミッターオフ消失＋
        #       pit_lane_secが計測不能＝ピットタイミング学習も消える連鎖崩壊が起きる。
        #   (3) 発話は上のSDK接近境界で先行。ここは境界が取れない環境のフォールバックだけ。
        if onPit is True and prev['onPit'] is False:
            # 状態更新は無条件（低速の正規進入でも必ず走らせる）
            pit_enter_time = reader.read_double('SessionTime')   # 進入時刻を記録
            pit_enter_lap = int(lap) if isinstance(lap, (int, float)) else None
            pit_enter_pos = class_pos
            pit_exit_lap = None
            pit_enter_pct = reader.read_float('LapDistPct')
            pit_enter_fuel = fuel
            # ★WO-003：immutable DriverPitEventの訪問trackerをここで開始する。
            #   entry factとPlan参照はこのframeで凍結し、exit時のlatest Planで
            #   後付けしない。penalty証拠の畳み込みも、このentry frame自身の
            #   権威black_flagから開始する（早期accumulationステップは、この
            #   ifブロックがまだ走っていないため、このframe自身は拾えない）。
            _pit_visit_entry_fact = driver_pit_event_mod.PitBoundaryFact(
                lap=pit_enter_lap,
                session_time_s=pit_enter_time,
                source_frame_sequence=_race_facts_snapshot['source_frame']['sequence'],
                class_position=pit_enter_pos,
                lap_dist_pct=pit_enter_pct,
                fuel_l=pit_enter_fuel,
            )
            _pit_visit_plan_reference = driver_pit_event_mod.freeze_plan_reference(
                _frame_entry_plan,
                race_instance_id=_race_facts_snapshot['race_instance_id'],
                session_num=_race_facts_snapshot['session_num'])
            _pit_visit_entry_race_instance_id = _race_facts_snapshot['race_instance_id']
            _pit_visit_entry_session_num = _race_facts_snapshot['session_num']
            _pit_visit_penalty_state = driver_pit_event_mod.observe_black_flag_frame(
                driver_pit_event_mod.initial_visit_penalty_state(),
                _race_facts_snapshot['black_flag'])
            pit_repair_start_s = damage_s
            pit_stall_start_time = None
            pit_stall_total_s = 0.0
            pit_service_flags_seen = None
            # ★Build 266 Codex差戻し#1：任意修理が"未実施のままピットアウト"を検知する。
            #   進入時の値は最大値の初期シードにすぎない。実際の観測は下の「ピット中の
            #   最大値更新」ブロックが毎フレーム続ける。ボックス付近で接触した場合、
            #   PitOptRepairLeft は進入後に初めて非ゼロになるため、進入時だけでは取れない。
            _pit_repair_opt_observed_max = repair_opt or 0.0
            _pit_damage_s_max = damage_s or 0.0
            _pit_service_tracker = session_race_state_mod.init_pit_service_tracker()
            # Phase C scoring edge.  Prefer the fresh driver-facing forecast
            # that was available immediately before entry, then score it
            # against the actual class position at pit exit.
            _pit_flags_entry = reader.read_int('SessionFlags') or 0
            _pit_caution_entry = 'caution' if (_pit_flags_entry & 0xC000) else 'green'
            _pit_calibration_entry = pit_loss_calibrator.get_summary(
                session_track, session_car_model, _pit_caution_entry)
            _pit_cls_positions = reader.read_int_array('CarIdxClassPosition', 64)
            _pit_last_laps = reader.read_float_array('CarIdxLastLapTime', 64)
            _pit_snapshot_cars = []
            if player_class_id is not None and player_class_id >= 0:
                for _pci in range(64):
                    if _pci == player_car_idx or car_class_map.get(_pci) != player_class_id:
                        continue
                    _pit_snapshot_cars.append({
                        'car_idx': _pci,
                        'class_id': car_class_map.get(_pci),
                        'car_number': car_number_map.get(_pci),
                        'class_position': (
                            _pit_cls_positions[_pci]
                            if _pit_cls_positions and _pci < len(_pit_cls_positions)
                            else None),
                        'lap': (
                            car_laps_all[_pci]
                            if car_laps_all and _pci < len(car_laps_all) else None),
                        'lap_dist_pct': (
                            car_dist_all[_pci]
                            if car_dist_all and _pci < len(car_dist_all) else None),
                        'last_lap_time': (
                            _pit_last_laps[_pci]
                            if _pit_last_laps and _pci < len(_pit_last_laps) else None),
                        'on_pit_road': bool(
                            car_on_pitroad_all[_pci]
                            if car_on_pitroad_all and _pci < len(car_on_pitroad_all)
                            else False),
                        'track_surface': (
                            car_surface_all[_pci]
                            if car_surface_all and _pci < len(car_surface_all) else None),
                    })
            _pit_snapshot_id = "%s:%s:%s" % (
                cur_snum,
                round(pit_enter_time, 3) if pit_enter_time is not None else 'na',
                player_car_idx)
            _pit_entry_forecast = pit_exit_forecaster_mod.forecast_at_pit_entry(
                snapshot={
                    'snapshot_id': _pit_snapshot_id,
                    'session_num': cur_snum,
                    'session_time': pit_enter_time,
                    'player_car_idx': player_car_idx,
                    'player_class_id': player_class_id,
                    'player_class_position': class_pos,
                    'player_lap': lap,
                    'cars': _pit_snapshot_cars,
                },
                calibration=_pit_calibration_entry)
            # The forecast the driver could see immediately before committing
            # to pit road is the value that must be scored after exit.  Reuse
            # it only while it is fresh; otherwise fall back to the entry-edge
            # snapshot rather than carrying a stale forecast across a lap.
            if (isinstance(pit_exit_forecast_live, dict)
                    and pit_exit_forecast_live.get('available')
                    and isinstance(pit_exit_forecast_live_at, (int, float))
                    and isinstance(pit_enter_time, (int, float))
                    # telemetry_live is intentionally emitted every 3s; allow
                    # one full cadence plus scheduling jitter.
                    and 0 <= pit_enter_time - pit_exit_forecast_live_at <= 4.0):
                pit_exit_forecast_shadow = pit_exit_forecast_live
            else:
                pit_exit_forecast_shadow = _pit_entry_forecast
            _pit_cycle_armed = pit_cycle_tracker.begin(
                pit_exit_forecast_shadow, pit_enter_time, lap)
            last_pit_cycle_outcome = None
            if _pit_cycle_armed:
                log('PIT CYCLE armed: ' + json.dumps(
                    _pit_cycle_armed, ensure_ascii=False, separators=(',', ':')))
            log("PIT EXIT SHADOW forecast: " + json.dumps(
                pit_exit_forecast_shadow, ensure_ascii=False, separators=(',', ':')))
            # ★八木さん実走ログ 7-4：ここでは再武装しない。進入の一瞬のちらつきでも
            #   この行が走り、同一ピットアウトでの二度目を許してしまうため。
            #   再武装は上の「確定したピット訪問」判定だけが行う。
            # 先行通知済みなら重複させない。未通知環境のみここでフォールバック。
            if not pit_entry_announced_stop and _pit_entry_speed_ok:
                _publish_or_stage({'type': 'radio', 'trigger': 'pit_entry',
                    'message': 'Watch the limit line, limiter on.'})
                pit_entry_announced_stop = True

        if prev['onPit'] is True and onPit is False and onTrack is True:
            pit_exit_lap = lap
            # ── ピットレーン所要時間を実測（進入→退出のSessionTime差）──
            # 耐久のピットウィンドウ予測(復帰順位・トラフィック回避)の土台。1階記憶に残す。
            pit_lane_sec = None
            _pit_exit_session_time = reader.read_double('SessionTime')
            if pit_stall_start_time is not None and _pit_exit_session_time is not None:
                pit_stall_total_s += max(0.0, _pit_exit_session_time - pit_stall_start_time)
                pit_stall_start_time = None
            # ★WO-003 REVISE 2：pit滞在中のsustained reconnectで汎用
            #   `_sig_reset`経路がlegacy `pit_enter_time`をNone化しても、
            #   凍結済み`_pit_visit_entry_fact.session_time_s`を同一訪問・
            #   同一identityの時だけlane duration計算のfallbackに使う。
            #   tracker無し・identity不一致では別訪問の時刻を使わず
            #   fail-closedで`None`のまま（下のfinalizeブロック自体を
            #   skipさせる）。
            _pit_lane_entry_time_s = driver_pit_event_mod.resolve_lane_entry_time_s(
                legacy_pit_enter_time_s=pit_enter_time,
                entry_fact=_pit_visit_entry_fact,
                entry_race_instance_id=_pit_visit_entry_race_instance_id,
                entry_session_num=_pit_visit_entry_session_num,
                exit_race_instance_id=_race_facts_snapshot['race_instance_id'],
                exit_session_num=_race_facts_snapshot['session_num'])
            if _pit_lane_entry_time_s is not None and _pit_exit_session_time is not None:
                pit_lane_sec = round(_pit_exit_session_time - _pit_lane_entry_time_s, 1)
            pit_enter_time = None
            # ⑥ フォールバック：EngineWarningsのリミッタービットが未検知でこのストップでまだ鳴らして
            # いなければ、ピットレーン退出(OnPitRoad False)の瞬間に「リミッターオフ」を鳴らす。
            # ★八木さん実走ログ 7-4：OnPitRoad true→false が唯一の発火点。
            if not limiter_off_announced_stop:
                _publish_or_stage({'type': 'radio', 'trigger': 'limiter_off',
                    'message': 'Limiter off. Hold pace on the out-lap.'})
                limiter_off_announced_stop = True
            else:
                log('LIMITER_OFF_SUPPRESSED reason=already_announced_for_pit_cycle')
            # 出口直後の二重コールは廃止。ここでは limiter_off だけを発話する。
            pit_entry_announced_stop = False
            # Canonical exit comes from the known SDK boundary, not a lane
            # duration heuristic. Unknown entry/time stays unresolved; the
            # calibrator independently rejects missing/implausible samples.
            if onPit is False:
                _exit_pct = reader.read_float('LapDistPct')
                _fuel_added = (
                    round(max(0.0, fuel - pit_enter_fuel), 2)
                    if fuel is not None and pit_enter_fuel is not None else None)
                # ★Build 266 Codex差戻し#1：実消費秒は「ピット訪問中に見えた damage_s の
                #   最大値」から退出時の残りを引く。進入時の値を基準にすると、ボックス内で
                #   接触して damage_s が増えたケースで負になり 0 に潰れる。
                _repair_basis_s = max(
                    pit_repair_start_s if isinstance(pit_repair_start_s, (int, float)) else 0.0,
                    _pit_damage_s_max if isinstance(_pit_damage_s_max, (int, float)) else 0.0)
                _repair_done = round(max(0.0, _repair_basis_s - damage_s), 1)
                # ★Codex限定レビュー P1(#1)：実施／未実施は「退出時の残秒が0」では判定
                #   しない。取消しても実施しても0になるため区別できない。ピット中に
                #   実時間へ沿って消化された秒（countdown_s）だけを実施の証拠にする。
                #   ・取消して燃料だけで出た → countdown_s ≈ 0 → not_taken
                #   ・実際に修理した          → countdown_s ≈ max_s → taken
                _pit_repair_outcome = session_race_state_mod.classify_optional_repair(
                    _pit_service_tracker)
                _session_race_state = session_race_state_mod.record_optional_repair_outcome(
                    _session_race_state, tracker=_pit_service_tracker,
                    lap=int(lap) if isinstance(lap, (int, float)) else None)
                if _pit_repair_outcome != 'none':
                    log('SESSION RACE STATE optional_repair_outcome=%s '
                        'observed_max_in_pit=%.1f countdown_s=%.1f repair_done=%.1f '
                        'first_seen_on_pit_road=%s'
                        % (_pit_repair_outcome,
                           (_pit_service_tracker or {}).get('max_s') or 0.0,
                           (_pit_service_tracker or {}).get('countdown_s') or 0.0,
                           _repair_done,
                           _session_race_state['damage_state'].get(
                               'optional_repair_first_seen_on_pit_road')))
                if _pit_repair_outcome == 'not_taken':
                    _session_race_state = session_race_state_mod.invalidate_assumptions(
                        _session_race_state, 'optional_repair_observed_but_not_taken')
                _pit_repair_opt_observed_max = None
                _pit_damage_s_max = None
                _pit_service_tracker = session_race_state_mod.init_pit_service_tracker()
                _classification = 'calibration'
                _fuel_capacity_known = bool(
                    isinstance(session_effective_fuel_capacity_l, (int, float))
                    and session_effective_fuel_capacity_l > 0)
                _full_refuel_reference = bool(
                    _fuel_added is not None
                    and _fuel_added >= 0.2
                    and _fuel_capacity_known
                    and fuel is not None
                    and fuel >= (
                        session_effective_fuel_capacity_l
                        - max(0.5, session_effective_fuel_capacity_l * 0.01)))
                if _repair_done > 0.5:
                    _classification = 'repair'
                elif pit_stall_total_s > 45.0:
                    _classification = 'long_stop'
                elif pit_stall_total_s < 1.0 and (_fuel_added is None or _fuel_added < 0.2):
                    _classification = 'drive_through'
                elif _fuel_added is None:
                    _classification = 'fuel_delta_unknown_reference'
                elif (_fuel_added is not None and _fuel_added >= 0.2
                      and not _fuel_capacity_known):
                    # 容量がまだ届いていない給油は、満タンか通常量か分類できない。
                    # 推測でcalibrationへ混ぜず、観測記録だけ残す。
                    _classification = 'fuel_capacity_unknown_reference'
                elif _full_refuel_reference:
                    # 満タン給油は観測記録として残すが、最適な通常サービス量の
                    # pit-loss baseline には混ぜない。
                    _classification = 'full_refuel_reference'
                # ★WO-002：このpit exitと同じframeで既に読んだ権威snapshotを使う。
                #   ここで再読込しない（同じframeの根拠であることを保証するため）。
                _flags = _race_facts_snapshot['session_flags']['raw_value'] or 0
                _caution = 'caution' if (_flags & 0xC000) else 'green'
                # ★WO-002 REVISE 1（差戻し#1）：driver_pit_sequenceの単一owner
                #   はsnapshotそのもの。以前はsampleへ書く値とsnapshot本体を
                #   別々にincrementしており、同じexit frameでsnapshot本体=旧値・
                #   sample=新値という食い違いが起きていた。`with_incremented_pit_
                #   sequence()`はraw flags/SessionTime/source frameを再読込せず、
                #   既存snapshotのdriver_pit_sequenceだけを+1した新しいsnapshotを
                #   返す（このifブロック自体がOnPitRoad true->false遷移で1回しか
                #   通らないため、二重incrementしない）。以後この frame 内の
                #   sampleと次frameへのcarry-forward（`driver_pit_sequence`
                #   ローカル変数）は、両方ともこの更新後snapshotから取る。
                _race_facts_snapshot = race_facts_mod.with_incremented_pit_sequence(
                    _race_facts_snapshot)
                driver_pit_sequence = _race_facts_snapshot['driver_pit_sequence']
                log('RACE FACTS SNAPSHOT pit_exit driver_pit_sequence=%s '
                    'source_frame_sequence=%s race_instance_id=%s' % (
                        _race_facts_snapshot['driver_pit_sequence'],
                        _race_facts_snapshot['source_frame']['sequence'],
                        _race_facts_snapshot['race_instance_id']))
                # ★WO-003：immutable DriverPitEventをこの確定退出で一度だけfinalizeする。
                #   このexit frame自身の権威black_flagを畳み込んでから解決する——
                #   訪問中のtrue観測はこのexit frameがfalseでも消えない
                #   （observe_black_flag_frameはtrueを一度観測したら上書きしない）。
                if _pit_visit_penalty_state is None:
                    _pit_visit_penalty_state = driver_pit_event_mod.initial_visit_penalty_state()
                _pit_visit_penalty_state = driver_pit_event_mod.observe_black_flag_frame(
                    _pit_visit_penalty_state, _race_facts_snapshot['black_flag'])
                if _pit_visit_entry_fact is None:
                    # 訪問trackerが無い（例：訪問中にrace/session identityが変わり
                    #   上のresetでtrackerが消えた）。実測できる範囲だけでfail-closedに
                    #   finalizeする——別訪問を合成しない。
                    _pit_visit_entry_fact = driver_pit_event_mod.PitBoundaryFact(
                        lap=pit_enter_lap, session_time_s=None, source_frame_sequence=None,
                        class_position=pit_enter_pos, lap_dist_pct=pit_enter_pct,
                        fuel_l=pit_enter_fuel)
                _pit_visit_black_flag = dict(_pit_visit_penalty_state)
                _driver_pit_event_exit_fact = driver_pit_event_mod.PitBoundaryFact(
                    lap=pit_exit_lap,
                    session_time_s=_pit_exit_session_time,
                    source_frame_sequence=_race_facts_snapshot['source_frame']['sequence'],
                    class_position=class_pos,
                    lap_dist_pct=_exit_pct,
                    fuel_l=round(fuel, 2) if fuel is not None else None,
                )
                _driver_pit_event_service_fact = driver_pit_event_mod.PitServiceFact(
                    fuel_added_l=_fuel_added,
                    lane_total_s=pit_lane_sec,
                    stall_s=round(pit_stall_total_s, 2),
                    repair_s=_repair_done,
                    tire_service='unknown',
                )
                _driver_pit_event = driver_pit_event_mod.finalize_driver_pit_event(
                    race_instance_id=_race_facts_snapshot['race_instance_id'],
                    session_num=_race_facts_snapshot['session_num'],
                    driver_pit_sequence=_race_facts_snapshot['driver_pit_sequence'],
                    entry_fact=_pit_visit_entry_fact,
                    exit_fact=_driver_pit_event_exit_fact,
                    service_fact=_driver_pit_event_service_fact,
                    visit_penalty_state=_pit_visit_penalty_state,
                    plan_reference=_pit_visit_plan_reference,
                    entry_race_instance_id=_pit_visit_entry_race_instance_id,
                    entry_session_num=_pit_visit_entry_session_num,
                )
                # ★WO-003 REVISE 1 P1-1：storeの衝突検知（同一pit_event_idに異なる
                #   内容）は、本来"起きてはならない"上流不変条件（sequenceの単一
                #   owner）の破損を捉える防御であり、検知そのものでpoll loop全体を
                #   落としてはならない（fail-closedはこのvisitのidentity trust
                #   低下として扱う——telemetry処理全体の停止という別種の障害に
                #   しない）。ただし衝突した非canonical eventはstoreに書けて
                #   いないので、DRIVER PIT EVENT/pit_events/pit_timing.
                #   driver_pit_eventへ正常eventとして投影しない。既存store event
                #   を代わりに「今回の訪問」として再投影することもしない
                #   （`_serialized_driver_pit_event`をNoneのままにし、下の
                #   projection群をすべてスキップする）。structured invariant
                #   errorだけを残し、poll loopとこのframeで計算できた他のfact
                #   （pit_loss_summary等）は継続する。
                _driver_pit_event_store_collision = False
                try:
                    _driver_pit_event_store, _driver_pit_event_inserted = (
                        driver_pit_event_mod.store_put(_driver_pit_event_store, _driver_pit_event))
                except driver_pit_event_mod.DriverPitEventCollisionError as _dpe_collision:
                    _driver_pit_event_store_collision = True
                    _driver_pit_event_inserted = False
                    log('DRIVER PIT EVENT INVARIANT ERROR: ' + json.dumps({
                        'type': 'driver_pit_event_store_collision',
                        'pit_event_id': _driver_pit_event.pit_event_id,
                        'race_instance_id': _driver_pit_event.race_instance_id,
                        'session_num': _driver_pit_event.session_num,
                        'driver_pit_sequence': _driver_pit_event.driver_pit_sequence,
                        'detail': str(_dpe_collision),
                    }, ensure_ascii=False, separators=(',', ':')))
                if _driver_pit_event_store_collision:
                    _serialized_driver_pit_event = None
                    _plan_collision_scope = (*_plan_identity, driver_pit_sequence)
                else:
                    # Apply only the same immutable event accepted by store.
                    _race_strategy_state, _pit_lifecycle_outcome = (
                        plan_lifecycle_mod.apply_pit_event(
                            _race_strategy_state, _driver_pit_event))
                    log('PLAN LIFECYCLE PIT: ' + json.dumps({
                        'frame': _source_frame_sequence, 'identity': _plan_identity,
                        'pit_event_id': _driver_pit_event.pit_event_id,
                        'decision_id': _pit_lifecycle_outcome.decision_id,
                        'status': _pit_lifecycle_outcome.status,
                        'reason': _pit_lifecycle_outcome.reason,
                        'active_plan_id': _race_strategy_state.active_plan_id,
                        'records': [plan_lifecycle_mod.serialize_plan_lifecycle_record(r)
                                    for r in _race_strategy_state.plan_records.values()
                                    if r.terminal_pit_event_id == _driver_pit_event.pit_event_id],
                    }, ensure_ascii=False))
                    _serialized_driver_pit_event = driver_pit_event_mod.serialize_driver_pit_event(
                        _driver_pit_event)
                    log('DRIVER PIT EVENT: ' + json.dumps(
                        _serialized_driver_pit_event, ensure_ascii=False, separators=(',', ':')))
                    # ★WO-003 REVISE 1 P1-2：pit_eventsはcanonical storeの
                    #   serialized legacy viewとして毎回丸ごと再構成する
                    #   （既存alias込み）——同一process・同一identityのreconnect
                    #   でstoreが保持されていれば、このviewも過去訪問を失わない。
                    pit_events = driver_pit_event_mod.legacy_pit_events_view(
                        _driver_pit_event_store)
                # 訪問完了。次の訪問のためtrackerを空へ戻す。
                _pit_visit_entry_fact = None
                _pit_visit_plan_reference = None
                _pit_visit_penalty_state = None
                _pit_visit_entry_race_instance_id = None
                _pit_visit_entry_session_num = None
                _pit_sample = {
                    'track': session_track, 'car_class': session_car_class,
                    'car_model': session_car_model,
                    'pit_entry_pct': pit_enter_pct, 'pit_exit_pct': _exit_pct,
                    'lane_total_s': pit_lane_sec,
                    'stall_s': round(pit_stall_total_s, 2),
                    'fuel_added_l': _fuel_added,
                    'exit_fuel_l': round(fuel, 2) if fuel is not None else None,
                    'effective_fuel_capacity_l': session_effective_fuel_capacity_l,
                    'reference_only': _classification in (
                        'full_refuel_reference',
                        'fuel_capacity_unknown_reference',
                        'fuel_delta_unknown_reference'),
                    # 316：停止中のPitSvFlags（サービス要求）にタイヤのbitが一度も無い時だけ'none'。
                    # 読めなければ'unknown'（給油のみの実測には使わない）。停止時間からは推定しない。
                    'tire_service': _pit_tyre_service(pit_service_flags_seen),
                    'black_flag': bool((_pit_visit_black_flag or {}).get('saw_true')),
                    'decision_id': active_decision_id,
                    'repair_s': _repair_done, 'caution_state': _caution,
                    'classification': _classification,
                    'session_num': cur_snum,
                    # ★WO-002：race/session/source-frame/pit-sequenceと逆引きできる
                    #   ようにする。black_flag_evidenceはこのvisit自身のframeから
                    #   copyした値で、後続frameのsnapshot更新で書き換わらない。
                    'race_instance_id': _race_facts_snapshot['race_instance_id'],
                    'source_frame_sequence': _race_facts_snapshot['source_frame']['sequence'],
                    'driver_pit_sequence': _race_facts_snapshot['driver_pit_sequence'],
                    'black_flag_evidence': race_facts_mod.project_black_flag_evidence(
                        _race_facts_snapshot, _fuel_added),
                }
                _pit_loss_summary = pit_loss_calibrator.add_pit_sample(_pit_sample)
                last_pit_service = {
                    'lane_total_s': pit_lane_sec,
                    'stall_s': round(pit_stall_total_s, 2),
                    'fuel_added_l': _fuel_added,
                    'session_num': cur_snum,
                }
                _pit_exit_finalized_this_frame = True
                # ★WO-003 REVISE 1 P1-1/P1-2：既存consumer互換のpit_eventsは
                #   上でcanonical storeからlegacy_pit_events_view()を使い丸ごと
                #   再構成済み（既存field込み）。衝突訪問（collision=True）は
                #   storeへ書けていないため、pit_eventsは前回のまま——このframeの
                #   拒否eventを別途appendしない。同一visitがsummary/broadcast/log
                #   で別IDにならない。
                if not _driver_pit_event_store_collision:
                    log('PIT EVENT FACT: ' + json.dumps(
                        pit_events[-1], ensure_ascii=False, separators=(',', ':')))
                _pit_exit_score = pit_exit_forecaster_mod.score_actual(
                    pit_exit_forecast_shadow, class_pos)
                _strategy_option_score = strategy_options_mod.score_execution(
                    strategy_options,
                    actual_entry_lap=pit_enter_lap,
                    actual_fuel_added_l=_fuel_added)
                _pit_learning_summary = pit_loss_calibrator.record_forecast_outcome(
                    session_track, session_car_model, _caution, _pit_exit_score)
                if isinstance(_pit_learning_summary, dict):
                    _pit_loss_summary = _pit_learning_summary
                _publish_or_stage({'type': 'pit_timing', 'pit_lane_sec': pit_lane_sec,
                           'track': session_track, 'car_class': session_car_class,
                           'car_model': session_car_model,
                           # ★スライス2：どの判断を実行した結果なのかを結合キーで示す。
                           #   これが無いと採点しても次回に使えない（＝捨てていた）。
                           'decision_id': active_decision_id,
                           'decision_plan': active_decision_plan,
                           'pos_in': pit_enter_pos, 'pos_out': class_pos,
                           'sample': _pit_sample, 'calibration': _pit_loss_summary,
                           # ★WO-003：pit_events/logと同一のpit_event_id/execution_relation/
                           #   classification_reasonを持つcanonical viewの投影。
                           'driver_pit_event': _serialized_driver_pit_event,
                           'pit_exit_forecast_shadow': pit_exit_forecast_shadow,
                           'pit_exit_forecast_score': _pit_exit_score,
                           'strategy_option_score': _strategy_option_score})
                log('STRATEGY OPTIONS outcome: ' + json.dumps(
                    _strategy_option_score, ensure_ascii=False, separators=(',', ':')))
                log("PIT EXIT SHADOW actual: " + json.dumps({
                    'snapshot_id': (
                        pit_exit_forecast_shadow.get('snapshot_id')
                        if isinstance(pit_exit_forecast_shadow, dict) else None),
                    'actual_class_position': class_pos,
                    'score': _pit_exit_score,
                }, ensure_ascii=False, separators=(',', ':')))
                log('PIT timing: lane ' + str(pit_lane_sec) + 's  P' + str(pit_enter_pos) + '->P' + str(class_pos))
                # Exact fill + IN-line -> OUT-line loss.  This makes the
                # per-litre service estimate auditable from a normal debug log.
                log('PIT SERVICE sample: ' + json.dumps({
                    'fuel_added_l': _fuel_added,
                    'stall_s': round(pit_stall_total_s, 2),
                    'lane_total_s': pit_lane_sec,
                    'tire_service': _pit_sample['tire_service'],
                    'classification': _classification,
                    'fuel_service': (
                        _pit_loss_summary.get('fuel_service')
                        if isinstance(_pit_loss_summary, dict) else None),
                }, ensure_ascii=False, separators=(',', ':')))
                pit_exit_forecast_shadow = None

        # WO-007 transaction boundary: exit -> finish close -> commands.
        if (_plan_closed_identity == _plan_identity
                and _plan_scope_close_applied != _plan_identity):
            _plan_scope_close_applied = _plan_identity
            _race_strategy_state, _finish_close = plan_lifecycle_mod.close_scope(
                _race_strategy_state, reason='session_end')
            log('PLAN LIFECYCLE SCOPE CLOSED: reason=session_end frame=%s status=%s'
                % (_source_frame_sequence, _finish_close.status))
        _post_event_active = plan_lifecycle_mod.active_plan_view(_race_strategy_state)
        active_decision_id = _post_event_active.decision_id if _post_event_active else None
        active_decision_plan = (plan_lifecycle_adapter.legacy_decision_projection(
            _post_event_active) if _post_event_active else None)
        if (_post_event_active is None and _active_plan_record_this_frame is not None
                and any(r.phase == 'executed' and fixed_target_authority_mod.constraint(r)
                        and r.decision_id == _active_plan_record_this_frame.decision_id
                        for r in _race_strategy_state.plan_records.values())):
            strategy_options = None
        if _post_event_active is None and _pit_exit_finalized_this_frame:
            # WO-019: a finalized visit (any relation, any fuel amount — including a 0 L
            # penalty stop and an executed driver-amended target) leaves no active Plan. Every
            # pre-visit snapshot is retired here; it must not be re-committed as a "new"
            # decision. The next plan (if a further stop is needed) comes only from the
            # post-stop measured state through the normal recalculation path.
            if isinstance(strategy_options, dict):
                log('STRATEGY OPTIONS invalidated: reason=post_service_requires_fresh_recalculation '
                    'snapshot_id=%s' % strategy_options.get('snapshot_id'))
            strategy_options = None
            _pending_recalculations = queue_recalculation(
                _pending_recalculations, reason='post_service',
                dedupe_key=(_serialized_driver_pit_event or {}).get('pit_event_id'))
        if _post_event_active is None:
            if _session_race_state.get('active_plan') is not None:
                _session_race_state = session_race_state_mod.clear_active_plan(_session_race_state)
            strategy_options_decision_sent = False
            strategy_options_box_call_sent = False
        _post_event_awaiting = plan_lifecycle_adapter.current_awaiting_record(_race_strategy_state)
        if _post_event_awaiting is None:
            pending_strategy_proposal = None
            strategy_options_proposal_sent = False
            strategy_proposal_delivery_state = None
        _authority_total, _authority_reserve = finish_authority_geometry(
            lapsTot, max(1, int(lap)) if isinstance(lap, (int, float)) else None,
            _milestone_laps if not _is_time_race else None, _lap_finish_upper,
            session_race_state_mod.recent_median(clean_fuel_per_lap_hist))
        _wo008_inputs = fixed_target_authority_mod.build_inputs(
            race_instance_id=_race_facts_snapshot['race_instance_id'],session_num=cur_snum,
            source_frame_sequence=_source_frame_sequence,
            session_time_s=_race_facts_snapshot['source_frame']['session_time_s'],
            current_lap=(int(_wo008_raw_lap) if fixed_target_authority_mod.finite(_wo008_raw_lap) and _wo008_raw_lap==int(_wo008_raw_lap) else None),
            total_laps=_authority_total,lap_dist_pct=reader.read_float('LapDistPct'),fuel_level_l=fuel,
            avg_fuel_per_lap_l=session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
            clean_laps_sampled=len(clean_fuel_per_lap_hist),effective_capacity_l=session_effective_fuel_capacity_l,
            driver_pit_sequence=driver_pit_sequence,is_lap_race=is_race_session and not _is_time_race,
            reserve_l=_authority_reserve, multi_stop=None)
        _reference_flag=_race_facts_snapshot.get('black_flag') or {}
        _reference_source=_race_facts_snapshot['source_frame']
        _reference_flag_fresh=(_reference_flag.get('freshness')=='fresh'
            and _reference_flag.get('source_frame_sequence')==_source_frame_sequence
            and _reference_flag.get('observed_session_time')==_reference_source.get('session_time_s'))
        _fuel_reference_current={**_wo008_inputs,'time_remaining_s':timeRemain,
            'race_format':_race_plan.get('kind') if _is_time_race else 'laps','configured_duration_s':_configured_duration_s,
            'cust_id':info.get('player_cust_id'),'car_model':session_car_model,
            'track':info.get('track_display') or session_track,'track_raw':session_track,
            'black_flag':_reference_flag.get('state') if _reference_flag_fresh else 'unknown',
            'telemetry_available':True,'source_available':True,'on_track':onTrack,'on_pit_road':onPit,
            'scope_closed':_plan_closed_identity==_plan_identity,
            'collision':bool(_plan_collision_scope and _plan_collision_scope[:2]==_plan_identity),
            'session_finished':not is_race_session or cur_ss>=5,
            'snapshot_id':(_last_committed_canonical or {}).get('snapshot_id'),
            'current_measured_rate_l_per_lap':session_race_state_mod.recent_median(fuel_per_lap_hist,minimum=1),
            'current_measured_samples':len(fuel_per_lap_hist),
            'current_measured_pace_s':session_race_state_mod.recent_median(clean_lap_time_hist,minimum=1),
            'current_measured_pace_samples':len(clean_lap_time_hist)}
        # Reference input is queued by the socket thread. All validation,
        # registration/cancellation and publication happen in this poll owner.
        for _reference_request in _consume_fuel_references():
            _reference_ack={k:_reference_request.get(k) for k in ('command_id','bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence','race_instance_id','session_num')}
            _reference_ack.update(type='fuel_reference_ack',outcome='rejected',decision_id=None)
            _reference_digest=fuel_reference_mod.request_digest(_reference_request)
            _reference_key=_reference_request.get('command_id')
            _reference_prior=_reference_request_receipts.get(_reference_key) if isinstance(_reference_key,str) else None
            if _reference_prior is not None:
                if (_reference_digest is not None and _reference_digest==_reference_prior['digest']
                        and _reference_request.get('bridge_process_epoch')==canonical_mod.PROCESS_EPOCH
                        and _reference_request.get('race_instance_id')==_fuel_reference_current['race_instance_id']
                        and _reference_request.get('session_num')==_fuel_reference_current['session_num']):
                    # Receipt retry only: never register, dispatch or activate again.
                    _publish_or_stage(copy.deepcopy(_reference_prior['ack']))
                else:
                    _reference_ack['reason']='reference_command_collision_or_scope_changed'
                    _publish_or_stage(_reference_ack)
                continue
            _reference_pub=_canonical_publications.get(_reference_request.get('canonical_snapshot_id'))
            _reference_normalized={**_reference_request,'snapshot_id':_reference_request.get('canonical_snapshot_id'),'snapshot_sequence':_reference_request.get('canonical_snapshot_sequence')}
            _reference_error=fuel_reference_mod.reference_error(_reference_normalized,_reference_pub,_fuel_reference_current)
            if _reference_request.get('bridge_process_epoch')!=canonical_mod.PROCESS_EPOCH:_reference_error='bridge_process_epoch_mismatch'
            if _recovery_error or _plan_gate_reason:_reference_error=_recovery_error or _plan_gate_reason
            if _reference_error is None and _reference_request.get('mode')=='invalidate':
                _reference_old=_race_strategy_state.plan_records.get(_reference_request.get('replaces_decision_id')) if _race_strategy_state else None
                if _reference_old and fuel_reference_mod.reference_of(_reference_old):
                    _race_strategy_state,_=plan_lifecycle_mod.cancel_plan(_race_strategy_state,decision_id=_reference_old.decision_id,reason='reference_withdrawn_or_evidence_changed')
                    _reference_ack.update(outcome='cancelled',decision_id=_reference_old.decision_id)
                else:_reference_error='reference_decision_unavailable'
            elif _reference_error is None:
                _reference_calculation=fuel_reference_mod.proposal(_reference_normalized,_reference_pub,_fuel_reference_current,time.time())
                if _reference_calculation.get('available'):
                    _race_strategy_state,_reference_record=register_fuel_reference_candidate(_race_strategy_state,_reference_calculation,_fuel_reference_current,_reference_request.get('replaces_decision_id'))
                    if _reference_record:
                        _reference_ack.update(outcome='registered',decision_id=_reference_record.decision_id)
                    else:_reference_error='reference_registration_rejected'
                else:_reference_error=_reference_calculation.get('reason')
            _reference_ack['reason']=_reference_error
            if _reference_digest is not None and isinstance(_reference_key,str):
                _reference_request_receipts[_reference_key]={'digest':_reference_digest,'ack':copy.deepcopy(_reference_ack)}
                if len(_reference_request_receipts)>1024:
                    del _reference_request_receipts[next(iter(_reference_request_receipts))]
            _publish_or_stage(_reference_ack)
        for _reference_check in list(_race_strategy_state.plan_records.values()):
            _owned_ref=fuel_reference_mod.reference_of(_reference_check)
            if _owned_ref is None or _reference_check.phase not in ('active','awaiting_driver'):continue
            _reference_check_inputs=fuel_reference_mod.inputs_for_record(_reference_check,_wo008_inputs,_fuel_reference_current,canonical_mod.PROCESS_EPOCH)
            _reference_verdict=fixed_target_authority_mod.evaluate(_reference_check_inputs,_reference_check.target_lap,frozen_set=_reference_check.set_fuel_l)
            _reference_elapsed=_fuel_reference_current['session_time_s']-_owned_ref['created_session_time_s']
            _reference_obsolete=_owned_ref['process_epoch']!=canonical_mod.PROCESS_EPOCH
            _reference_expired=_reference_check.phase=='awaiting_driver' and _reference_elapsed>=30
            if _reference_obsolete or _reference_expired or _reference_verdict.get('reason')=='reference_stop_not_required':
                _race_strategy_state,_=plan_lifecycle_mod.cancel_plan(_race_strategy_state,decision_id=_reference_check.decision_id,reason='reference_process_changed' if _reference_obsolete else 'reference_expired' if _reference_expired else 'reference_stop_not_required')
            elif _reference_check.phase=='active' and not _reference_verdict.get('available') and not _plan_gate_reason and not any(r.phase=='awaiting_driver' and fuel_reference_mod.reference_of(r) for r in _race_strategy_state.plan_records.values()):
                _revised_reference=fuel_reference_mod.replan(_reference_check,_fuel_reference_current)
                if _revised_reference.get('available'):
                    _race_strategy_state,_=register_fuel_reference_candidate(_race_strategy_state,_revised_reference,_fuel_reference_current)
                    log('FUEL REFERENCE RECONSENT REQUIRED: predecessor='+_reference_check.decision_id)
        if pending_strategy_proposal:
            _pending_native=_race_strategy_state.plan_records.get(pending_strategy_proposal.get('decision_id'))
            if _pending_native is None or _pending_native.phase!='awaiting_driver':
                pending_strategy_proposal=None;strategy_options_proposal_sent=False;strategy_proposal_delivery_state=None
        _reference_active=plan_lifecycle_mod.active_plan_view(_race_strategy_state)
        _wo008_inputs=fuel_reference_mod.inputs_for_record(_reference_active,_wo008_inputs,_fuel_reference_current,canonical_mod.PROCESS_EPOCH)
        if _recovery_constraint is not None and not _recovery_error and _plan_closed_identity!=_plan_identity and not _plan_collision_scope and onPit is False and onTrack is True and _pit_visit_entry_fact is None:
            _target=_recovery_constraint_record.target_lap
            _fresh_constraint=fixed_target_authority_mod.evaluate(_wo008_inputs,_target)
            if not _fresh_constraint.get('available') and _target==_wo008_inputs.get('current_lap'):
                _mu=_wo008_inputs.get('avg_fuel_per_lap_l');_F=_wo008_inputs.get('fuel_level_l');_C=_wo008_inputs.get('crossings_to_finish');_q=_wo008_inputs.get('lap_dist_pct')
                if all(fixed_target_authority_mod.finite(v) for v in (_mu,_F,_C,_q)):
                    _fresh_set=math.ceil(max(0,_mu*(_C-_q)+_wo008_inputs['reserve_l']-_F))
                    _fresh_constraint=fixed_target_authority_mod.evaluate(_wo008_inputs,_target,frozen_set=_fresh_set)
            if _fresh_constraint.get('available'):
                _new_basis=canonical_mod.clean(_recovery_constraint_record.plan_basis)
                _new_basis.update(driver_target_constraint=canonical_mod.clean(_recovery_constraint),
                  recovery_origin_record_ref=dict(_recovery_origins['records'][_recovery_constraint_record.decision_id],
                    decision_id=_recovery_constraint_record.decision_id),
                  recovery_fresh_calculation=_fresh_constraint)
                _new_id=_this_frame_race_instance_id+':recovery:'+canonical_mod.PROCESS_EPOCH+':'+str(_source_frame_sequence)
                _race_strategy_state,_new_outcome=plan_lifecycle_mod.register_plan(_race_strategy_state,
                    decision_id=_new_id,race_instance_id=_this_frame_race_instance_id,session_num=cur_snum,
                    selected_plan=_recovery_constraint_record.selected_plan,phase='active',current_driver_pit_sequence=driver_pit_sequence,
                    created_source_frame_sequence=_source_frame_sequence,activation_source_frame_sequence=_source_frame_sequence,
                    plan_basis=_new_basis,target_lap=_target,add_fuel_l=_fresh_constraint['add_fuel_l'],set_fuel_l=_fresh_constraint['set_fuel_l'],
                    conditions=canonical_mod.clean(_recovery_constraint_record.conditions),validity_contract={'source':'fresh_recovery_wo008_calculation'},
                    evidence_snapshot_id='recovery:'+canonical_mod.PROCESS_EPOCH+':'+str(_source_frame_sequence),options_snapshot=canonical_mod.clean(_recovery_constraint_record.options_snapshot))
                if _new_outcome.status=='registered':
                    _recovery_constraint=None;active_decision_id=_new_id
                    active_decision_plan=plan_lifecycle_adapter.legacy_decision_projection(plan_lifecycle_mod.active_plan_view(_race_strategy_state))
                    log('RECOVERY CONSTRAINT NEW DECISION: '+_new_id)
            else:
                log('RECOVERY CONSTRAINT HELD: '+str(_fresh_constraint.get('reason')))
        _wo008_command_gate = (
            _recovery_error if _recovery_error else
            'identity_unsupported' if _recovery_status=='identity_unsupported' else
            'sdk_gap_execution_unverified' if active_decision_id in _recovery_gap_held_ids else
            'scope_closed' if _plan_closed_identity == _plan_identity else
            'pit_event_collision' if _plan_collision_scope and _plan_collision_scope[:2] == _plan_identity else
            'black_flag_' + _race_facts_snapshot['black_flag']['state']
            if _race_facts_snapshot['black_flag']['state'] != 'false' else
            'raw_pit_unavailable' if onPit is None else
            'raw_track_unavailable' if onTrack is None else
            'visit_open' if onPit is True or _pit_visit_entry_fact is not None else None)
        # WO-007: apply the staged WO-006 commands after actual pit and finish
        # transitions; all preceding Plan consumers were held.
        # The websocket thread only queues envelopes; successful speech is
        # impossible until the matching lifecycle ACK is broadcast here.
        _driver_plan_command_ledger = driver_plan_command_mod.ensure_scope(
            _driver_plan_command_ledger, _race_facts_snapshot['race_instance_id'], cur_snum)
        for _driver_plan_command in _staged_driver_plan_commands:
            (_race_strategy_state, _driver_plan_command_ledger,
             _driver_plan_ack, _driver_plan_recalculate) = apply_driver_plan_command(
                _race_strategy_state, _driver_plan_command_ledger,
                _driver_plan_command, race_facts_snapshot=_race_facts_snapshot,
                current_lap=(int(lap) if isinstance(lap, (int, float)) else None),
                laps_total=(int(lapsTot) if isinstance(lapsTot, int) else None),
                authority_inputs=_wo008_inputs,execution_gate=_wo008_command_gate,canonical_required=True)
            _driver_plan_ack.update({k:_driver_plan_command.get(k) for k in ('bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence')})
            if (_driver_plan_ack.get('bridge_process_epoch')==canonical_mod.PROCESS_EPOCH
                    and _driver_plan_ack.get('race_instance_id')==_race_facts_snapshot['race_instance_id']
                    and _driver_plan_ack.get('session_num')==cur_snum
                    and isinstance(_driver_plan_ack.get('canonical_snapshot_id'),str)
                    and isinstance(_driver_plan_ack.get('canonical_snapshot_sequence'),int)
                    and not isinstance(_driver_plan_ack.get('canonical_snapshot_sequence'),bool)):
                _last_driver_action=copy.deepcopy(_driver_plan_ack)
                _last_driver_action['canonical_ref_available']=_driver_plan_ack['canonical_snapshot_id'] in _canonical_publications
            if _driver_plan_ack.get('outcome') == 'applied':
                active_decision_id = None
                active_decision_plan = None
                _session_race_state = session_race_state_mod.clear_active_plan(
                    _session_race_state)
                pending_strategy_proposal = None
                strategy_options_proposal_sent = False
                strategy_proposal_delivery_state = None
                strategy_options_decision_sent = False
                strategy_options_box_call_sent = False
                if _driver_plan_ack.get('intent') == 'amend':
                    _amended_active = plan_lifecycle_mod.active_plan_view(_race_strategy_state)
                    active_decision_id = _amended_active.decision_id
                    active_decision_plan = plan_lifecycle_adapter.legacy_decision_projection(_amended_active)
                    strategy_options = plan_lifecycle_adapter.legacy_strategy_options_projection(_amended_active)
                    _options_projection_provenance={'projection_kind':'frozen_record_with_fixed_target_constraint',
                        'projection_record_ref':canonical_mod.record_view(_amended_active)['record_ref'],
                        'constraint_calculation_source':{'source_frame_sequence':_driver_plan_ack['authority_snapshot']['source_frame_sequence'],
                            'session_time_s':_driver_plan_ack['authority_snapshot']['session_time_s']}}
                    strategy_options_decision_sent = True
                    _session_race_state = session_race_state_mod.register_active_plan(
                        _session_race_state,plan_id=_amended_active.selected_plan,
                        plan_snapshot=strategy_options,snapshot_id=_amended_active.evidence_snapshot_id)
                    log('DRIVER TARGET SUCCESSOR: ' + json.dumps(_driver_plan_ack,ensure_ascii=False))
                if _driver_plan_ack.get('intent') == 'early_pit':
                    _declared_early_pit = {
                        'decision_id': _driver_plan_ack.get('decision_id'),
                        'race_instance_id': _race_facts_snapshot['race_instance_id'],
                        'session_num': cur_snum, 'driver_pit_sequence': driver_pit_sequence,
                        'lap': int(lap) if isinstance(lap, (int, float)) else None,
                        'command_id': _driver_plan_ack.get('command_id')}
                    log('DRIVER EARLY PIT DECLARED: ' + json.dumps(
                        _declared_early_pit, ensure_ascii=False, separators=(',', ':')))
                if _driver_plan_recalculate:
                    _pending_recalculations = queue_recalculation(
                        _pending_recalculations, reason='driver_plan_intent',
                        dedupe_key=_driver_plan_ack.get('command_id'))
            log('DRIVER PLAN COMMAND outcome=%s command_id=%s decision_id=%s reason=%s'
                % (_driver_plan_ack.get('outcome'), _driver_plan_ack.get('command_id'),
                   _driver_plan_ack.get('decision_id'), _driver_plan_ack.get('reason')))
            _publish_or_stage(_driver_plan_ack)
        _plan_gate_reason = (
            _recovery_error if _recovery_error else
            'identity_unsupported' if _recovery_status=='identity_unsupported' else
            'sdk_gap_execution_unverified' if active_decision_id in _recovery_gap_held_ids else
            'restart_constraint_pending' if _recovery_constraint is not None else
            'scope_closed' if _plan_closed_identity == _plan_identity else
            'pit_event_collision' if _plan_collision_scope and _plan_collision_scope[:2] == _plan_identity else
            'black_flag_' + _race_facts_snapshot['black_flag']['state']
            if _race_facts_snapshot['black_flag']['state'] != 'false' else
            'raw_pit_unavailable' if onPit is None else
            'raw_track_unavailable' if onTrack is None else
            'visit_open' if onPit is True or _pit_visit_entry_fact is not None else
            # WO-019: until the declared visit happens (or the declaration lapses), the old
            # opening snapshot must not be re-committed/announced against the Driver's call.
            'driver_early_pit_declared' if early_pit_declaration_outstanding(
                _declared_early_pit, state=_race_strategy_state,
                race_instance_id=_this_frame_race_instance_id, session_num=cur_snum,
                driver_pit_sequence=driver_pit_sequence, current_lap=lap) is not None else None)

        if _plan_gate_reason:
            log('PLAN EXECUTION HOLD resolved: frame=%s identity=%s reason=%s'
                % (_source_frame_sequence, _plan_identity, _plan_gate_reason))

        _driver_target_constraint = fixed_target_authority_mod.constraint(
            plan_lifecycle_mod.active_plan_view(_race_strategy_state))
        if _driver_target_constraint and not _plan_gate_reason:
            _constraint_record = plan_lifecycle_mod.active_plan_view(_race_strategy_state)
            _constraint_validation = fixed_target_authority_mod.evaluate(
                _wo008_inputs,_constraint_record.target_lap,frozen_set=_constraint_record.set_fuel_l)
            if not _constraint_validation.get('available'):
                _plan_gate_reason = 'authority_requires_new_decision'
                log('DRIVER TARGET AUTHORITY HOLD: '+str(_constraint_validation.get('reason')))
        _historical_batch=list(_pending_historical_settlements);_pending_historical_settlements.clear()
        for _history_request in _historical_batch:
            _history_kind=_history_request.get('kind');_history_payload=_history_request.get('payload')
            _history_ack={'type':'historical_settlement_ack','kind':_history_kind,'historical_only':True,
              'current_bridge_process_epoch':canonical_mod.PROCESS_EPOCH,'payload':copy.deepcopy(_history_payload),
              'applied':'rejected','reason':'unknown_origin_or_binding'}
            if isinstance(_history_payload,dict):
                _old_epoch=_history_payload.get('bridge_process_epoch');_archive=_recovery_archives.get(_old_epoch)
                if _archive and _recovery_restored and (_history_payload.get('race_instance_id'),_history_payload.get('session_num'))==(_this_frame_race_instance_id,cur_snum):
                    if _history_kind=='driver_plan_command' and _history_payload.get('cmd')=='driver_plan_reason':
                        _prior=driver_plan_command_mod.prior_ack(_archive['commands'],_history_payload.get('command_id'))
                        if _prior and all(type(_history_payload.get(k)) is type(_prior.get(k)) and _history_payload.get(k)==_prior.get(k) for k in ('bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence')):
                            _reason_ledger,_reason_outcome=driver_plan_command_mod.link_reason(_archive['commands'],command_id=_history_payload.get('command_id'),race_instance_id=_history_payload.get('race_instance_id'),session_num=_history_payload.get('session_num'),decision_id=_history_payload.get('expected_decision_id'),expected_revision=_history_payload.get('expected_revision'),reason_event_id=_history_payload.get('reason_event_id'),reason_text=_history_payload.get('reason_text'))
                            if _reason_outcome in ('linked','retry_no_op'):_recovery_archives[_old_epoch]=dict(_archive,commands=_reason_ledger)
                            _history_ack.update(command_id=_history_payload.get('command_id'),reason_event_id=_history_payload.get('reason_event_id'),intent='reason',outcome=_reason_outcome,applied='applied' if _reason_outcome=='linked' else _reason_outcome)
                    elif _history_kind=='driver_plan_command':
                        _norm,_err=driver_plan_command_mod.validate_envelope(_history_payload)
                        if not _err:
                            _,_delivery,_content=driver_plan_command_mod.classify_delivery(_archive['commands'],_history_payload)
                            if _delivery=='retry':
                                _history_ack.update(driver_plan_command_mod.prior_ack(_archive['commands'],_norm['command_id']));_history_ack.update(type='historical_settlement_ack',applied='retry_no_op')
                            elif _delivery=='collision':_history_ack['applied']='collision'
                    elif _history_kind=='box_delivery_report':
                        _historical_box,_original_ack=box_authority_delivery_mod.apply_report(_archive['box'],_history_payload)
                        if _original_ack['applied'] in ('applied','retry_no_op'):
                            _archive=dict(_archive,box=_historical_box);_recovery_archives[_old_epoch]=_archive
                            _history_ack.update(_original_ack);_history_ack['type']='historical_settlement_ack'
                    _history_ack.update({k:_history_payload.get(k) for k in ('bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence')})
            _publish_or_stage(_history_ack)
        for _box_report in _consume_box_delivery_reports():
            _box_delivery_ledger, _box_ack = box_authority_delivery_mod.apply_report(
                _box_delivery_ledger,_box_report if _box_report.get('bridge_process_epoch')==canonical_mod.PROCESS_EPOCH else {})
            _box_ack.update({k:_box_report.get(k) for k in ('bridge_process_epoch','canonical_snapshot_id','canonical_snapshot_sequence')})
            log('BOX DELIVERY REPORT: '+json.dumps(_box_ack,ensure_ascii=False))
            _publish_or_stage(_box_ack)

        # ── ピット秒読み診断 v2（2026-07-17）──
        # iRacing公式スポッター相当の「Your box」信号を出してるSDK変数を推測ゼロで特定するため、
        # ピット関連の全候補変数(PlayerTrackSurface/PlayerCarPitSvStatus/PitsOpen等)を実値付きでダンプ。
        # 値が変わった瞬間だけ吐く(前回のonPit条件で500行超の垂れ流し反省)。次のピット1回で正解確定。
        # ── ピット秒読み（ダート要望）★実装：iRacing公式スポッター相当を PlayerCarPitSvStatus で再現 ──
        # 診断ログ(20260717-1411)で決定的：PlayerCarPitSvStatus が 0→1 に変わる瞬間＝iRacing自身が
        # 「自分のボックスに完全停止＝サービス開始」と判定した瞬間。これが公式スポッターの「your box」信号。
        # 加えて PlayerTrackSurface: 2(接近中) → 1(ボックス位置) の遷移で「ボックス目前」も通知できる。
        try:
            _psurf   = reader.read_int('PlayerTrackSurface')
            _pss     = reader.read_int('PlayerCarPitSvStatus')
            _po      = reader.read_bool('PitsOpen')
            _ldp     = reader.read_float('LapDistPct')
            _spd_now = reader.read_float('Speed')
            _prev_psurf = prev.get('_psurf')
            _prev_pss   = prev.get('_pss')
            _session_time_now = reader.read_double('SessionTime')
            if onPit and _pss not in (None, 0):
                _sv_flags = reader.read_int('PitSvFlags')
                if _sv_flags is not None:
                    pit_service_flags_seen = (pit_service_flags_seen or 0) | _sv_flags
            if onPit and _pss not in (None, 0) and _prev_pss in (None, 0):
                pit_stall_start_time = _session_time_now
            elif (pit_stall_start_time is not None and _pss in (None, 0)
                    and _prev_pss not in (None, 0) and _session_time_now is not None):
                pit_stall_total_s += max(0.0, _session_time_now - pit_stall_start_time)
                pit_stall_start_time = None
            # ★★2026-07-20 ピットボックスまでの距離カウントダウン（Yuji要望）★★
            #   iRacingはボックス位置を直接くれないので、**自分のボックスを学習**する：
            #   最初の入庫で「到達した瞬間のLapDistPct」を記録し、次からそこまでの距離を数える。
            #   走るほど正確になる＝この製品の思想と同じ。Monzaのように短いピットでは
            #   間に合わない距離は自動的に飛ばされる（近い方から順に、まだ先の距離だけ言う）。
            if onPit and _ldp is not None and _ldp >= 0 and pit_box_pct is not None and track_length_m:
                _dpct = pit_box_pct - _ldp
                if _dpct > 0.5: _dpct -= 1.0
                elif _dpct < -0.5: _dpct += 1.0
                _dist_m = _dpct * track_length_m
                # ★2026-07-20 Codexレビュー P0-4：「現在距離 <= mark」だと、90m地点で初検出した時に
                #   150mを読み、10m地点からだと150/100/50/20を一気に読み上げてしまう。
                #   前回距離を持ち「previous > mark >= current」の**横断時だけ**鳴らす。
                #   最初の有効サンプルで既に通過済みのmarkは消化済みとして黙って捨てる。
                if 0 < _dist_m < 400:
                    if pit_prev_dist_m is None:
                        for _mark in (100, 50, 20):
                            if _dist_m <= _mark:
                                pit_marks_called.add(_mark)   # 既に通過＝読まない
                    elif _dist_m < pit_prev_dist_m and (pit_prev_dist_m - _dist_m) < 120:
                        # 近づいている時のみ（距離の逆行やラップ跨ぎの飛びでは鳴らさない）
                        for _mark in (100, 50, 20):
                            if pit_prev_dist_m > _mark >= _dist_m and _mark not in pit_marks_called:
                                pit_marks_called.add(_mark)
                                _publish_or_stage({'type': 'radio', 'trigger': 'pit_box_countdown',
                                    'meters': _mark, 'message': str(_mark) + ' metres.'})
                                break
                    pit_prev_dist_m = _dist_m
                else:
                    pit_prev_dist_m = None
            # ① ピットレーン内で"ボックス位置に到達"＝PlayerTrackSurface 2→1
            if (not onPit) and (pit_marks_called or pit_prev_dist_m is not None):
                pit_marks_called.clear(); pit_prev_dist_m = None   # コース復帰＝次の入庫に備え白紙化
            if onPit and _prev_psurf == 2 and _psurf == 1:
                if _ldp is not None and _ldp >= 0:
                    pit_box_pct = _ldp        # ★自分のボックス位置を学習（次回から秒読みできる）
                    log("PIT BOX learned at LapDistPct=%.4f (track=%.0fm)" % (_ldp, track_length_m or 0))
                    log("PIT BOX sdk_reference=%s session_num=%s (not used for calls)" % (
                        'unavailable' if driver_pit_trk_pct is None else '%.4f' % driver_pit_trk_pct, cur_snum))
                pit_marks_called.clear()
                _publish_or_stage({'type': 'radio', 'trigger': 'pit_box_here', 'message': 'Box here.'})
            # ② ★決定シグナル＝サービス開始(完全停止)。PlayerCarPitSvStatus 0→非0
            # 完全停止後の追加コールは遅い。最後の案内は「Box here.」で終える。
            # 値が変わった時だけ診断ログ（1541行の垂れ流し反省）
            _key = "%s|%s|%s|%s" % (_psurf, _pss, _po, onPit)
            if _key != prev.get('_pit_key'):
                log("PIT DIAG -> PlayerTrackSurface=%s(1=box/2=approach/3=track) PlayerCarPitSvStatus=%s PitsOpen=%s OnPitRoad=%s LapDistPct=%s Speed=%s" % (
                    str(_psurf), str(_pss), str(_po), str(onPit),
                    str(round(_ldp, 4) if _ldp is not None else None),
                    str(round(_spd_now, 1) if _spd_now is not None else None)))
                prev['_pit_key'] = _key
            prev['_psurf'] = _psurf
            prev['_pss']   = _pss
        except Exception as _pe:
            log("PIT DIAG error: " + str(_pe))

        # Phase B: learned entry/exit coordinates also define the clean on-track
        # comparison segment.  This runs every normal lap without driver input.
        if _pending_pit_memory:
            for _pit_memory_event in _apply_pit_memory(
                    pit_loss_calibrator, session_track, session_car_model,
                    'caution' if ((reader.read_int('SessionFlags') or 0) & 0xC000) else 'green',
                    cust_id=build_telemetry_identity_field(info)):
                _publish_or_stage(_pit_memory_event)
        _pit_loss_ldp = reader.read_float('LapDistPct')
        _pit_loss_flags = reader.read_int('SessionFlags') or 0
        _pit_loss_caution = 'caution' if (_pit_loss_flags & 0xC000) else 'green'
        _pit_loss_summary = pit_loss_calibrator.observe_normal_tick(
            track=session_track, car_model=session_car_model,
            caution_state=_pit_loss_caution,
            session_time=reader.read_double('SessionTime'),
            lap_dist_pct=_pit_loss_ldp,
            previous_lap_dist_pct=prev.get('_pit_loss_ldp'),
            on_pit_road=bool(onPit), on_track=bool(onTrack),
            player_track_surface=reader.read_int('PlayerTrackSurface'),
            session_num=cur_snum)
        prev['_pit_loss_ldp'] = _pit_loss_ldp
        if _pit_loss_summary is not None:
            _publish_or_stage({'type': 'pit_loss_calibration',
                       'track': session_track, 'car_model': session_car_model,
                       'calibration': _pit_loss_summary})
            log("PIT LOSS calibration: " + str(_pit_loss_summary))

        # ── マルチクラス・バトル検知 ────────────────────────────────────
        # CarIdxF2Time = iRacingダッシュボードと同じ相対タイム（EstTimeより正確）
        nearest_ahead_gap = None    # 毎ループ更新（前後の最近接ギャップ）
        nearest_behind_gap = None
        nearest_ahead_idx = None
        nearest_behind_idx = None
        _same_class_main = set()
        _rel_est_times = reader.read_float_array('CarIdxEstTime', 64)
        _rel_dist_pct = reader.read_float_array('CarIdxLapDistPct', 64)
        _faster_behind = []   # 316：今このframeで後方にいる速いクラス（接近が続いているか）
        if (player_car_idx >= 0 and onTrack and not onPit and not in_formation
                and not is_qualifying_session):
            car_f2_times   = reader.read_float_array('CarIdxF2Time', 64)
            car_last_laps  = reader.read_float_array('CarIdxLastLapTime', 64)
            car_on_track   = reader.read_int_array('CarIdxTrackSurface', 64)
            # CarIdxTrackSurface: -1=NotInWorld, 0=OffTrack, 1=InPitStall, 2=ApproachingPits, 3=OnTrack

            # ── 前後ギャップは CarIdxEstTime（コース上位置を時間で表す）で計算する ──
            # ⚠️旧実装はCarIdxF2Timeの差で計算してたが、F2Timeは「レースはリーダー差・練習/予選は
            #   自己ベストラップ」というiRacing仕様。練習だと"ベストラップの近い車との差"になり、
            #   実際のコース上車間と無関係な値(例0.02秒)が出るバグだった(2026/7/7 実走ログで判明)。
            #   EstTime差なら全セッション種別で"物理的にコース上で一番近い車"との時間差になる。
            car_est_times = reader.read_float_array('CarIdxEstTime', 64)
            if car_est_times and player_car_idx < len(car_est_times):
                p_et = car_est_times[player_car_idx]
                if p_et and p_et > 0:
                    for _ei, _et in enumerate(car_est_times):
                        if _ei == player_car_idx or not _et or _et <= 0:
                            continue
                        if car_on_track and car_on_track[_ei] not in (2, 3):  # コース上/ピット接近のみ
                            continue
                        # ★2026-07-12実走で発覚：CarIdxEstTimeは「今の周回内の経過時間」で周回ごとに
                        #   リセットされる値。周回数が違う(ラップダウン)車同士でも、たまたま周回内の
                        #   同じような位置にいると差が小さく出て「0.3秒差」等の誤検知になる
                        #   （実測：15.5秒離れた車が1秒後に0.0秒と誤警告）。同一周回の車同士でしか使わない。
                        if car_laps_all and lap is not None and _ei < len(car_laps_all) and car_laps_all[_ei] != lap:
                            continue
                        # 316：秒差は発話と共通の相対秒差。求まらない車は秒数の候補にしない。
                        _gd = relative_gap_mod.relative_gap_s(
                            player_car_idx, _ei, _rel_est_times,
                            _rel_dist_pct, car_class_est_map)
                        if _gd is None:
                            continue
                        if _gd < 0 and -_gd < 30 and (nearest_ahead_gap is None or -_gd < nearest_ahead_gap):
                            nearest_ahead_gap = -_gd
                            nearest_ahead_idx = _ei
                        elif _gd > 0 and _gd < 30 and (nearest_behind_gap is None or _gd < nearest_behind_gap):
                            nearest_behind_gap = _gd
                            nearest_behind_idx = _ei

            # ── 黄旗（同一ポーリングで記録し、停止車両と到着順を比較可能にする）──
            # 0xC000 = caution 系ビット。green -> caution の立ち上がりだけを事象とし、
            # 継続中の黄旗を毎ポーリング喋らない。時刻(flag_timestamp)は必ず持たせる。
            _yf_flags = reader.read_int('SessionFlags') or 0
            _yf_caution = bool(_yf_flags & 0xC000)
            if _yf_caution and not yellow_flag_active:
                yellow_flag_active = True
                yellow_flag_timestamp = time.time()
                if is_race_session and session_racing_started:
                    _publish_or_stage({'type': 'radio', 'trigger': 'yellow_flag',
                               'flag_timestamp': round(yellow_flag_timestamp, 3),
                               'source_timestamp': round(yellow_flag_timestamp, 3),
                               'session_time': round(_session_time_now, 3)
                               if isinstance(_session_time_now, (int, float)) else None,
                               'message': 'Yellow flag.'})
            elif not _yf_caution and yellow_flag_active:
                yellow_flag_active = False
                yellow_flag_timestamp = None

            # ── 停止/クラッシュ車両検知（コース上・オフトラックで動きが止まってる車）──
            # 1秒おきにLapDistPctの変化をサンプリングし、ほぼ動いてなければ「停止」とみなす。
            car_dist_pct = reader.read_float_array('CarIdxLapDistPct', 64)
            _snow = time.time()
            # CarIdxOnPitRoad: ピットレーン上の車を確実に除外（ホームストレート沿いのピットで
            # 停車中の車をコース上の停止車両と誤検知しないための保険。無ければNoneで無視される）
            car_on_pitroad = reader.read_int_array('CarIdxOnPitRoad', 64)
            if car_dist_pct and _snow - stopped_check_ts > 1.0:
                for _i, _dist in enumerate(car_dist_pct):
                    if _i == player_car_idx or _dist is None or _dist < 0:
                        continue
                    _surf = car_on_track[_i] if car_on_track and _i < len(car_on_track) else -1
                    _onpit = bool(car_on_pitroad[_i]) if car_on_pitroad and _i < len(car_on_pitroad) else False
                    if _surf not in (0, 3) or _onpit:  # ピット関連/未使用の車は対象外
                        car_pos_hist.pop(_i, None); car_stopped_since.pop(_i, None)
                        continue
                    _prev = car_pos_hist.get(_i)
                    if _prev is not None and abs(_dist - _prev[0]) < 0.0004:
                        if _i not in car_stopped_since:
                            car_stopped_since[_i] = _snow
                    else:
                        car_stopped_since.pop(_i, None)
                    car_pos_hist[_i] = (_dist, _snow)
                stopped_check_ts = _snow

            # ── 停止/クラッシュ車両の警告（前方のみ、2秒以上停止確定）──
            # Yuji方針：10秒圏内に入ったら1回だけ知らせる。高速接近でも回避時間を残す。
            # ⚠️2026-07-13実走で一度も発火しないバグが発覚：上のバトル検知ループは
            #   「同一周回の車同士でしか判定しない」フィルターが掛かっており（EstTimeが
            #   周回ごとにリセットされる値のため、異なる周回の車を比較すると誤検知するのが理由）、
            #   前方でスピン/クラッシュした車は高確率で周回数がズレるため、まさに検知したい瞬間に
            #   そのフィルターで弾かれて黙っていた。停止車検知はEstTimeでなくLapDistPct（周回内の
            #   位置%、周回数と無関係）の差で距離を測ることで、周回フィルターを使わずに済む形に分離した。
            # ⚠️後方(stopped_behind)は2026/7/5に廃止。元々はドライバーの心理的プレッシャーを
            # 和らげる目的だったが、武装/解除方式の検知漏れリスクがある機能を安全上クリティカル
            # でない用途に使うのはリスクに見合わない判断。前方(衝突リスクに直結)のみ残す。
            if car_stopped_since and car_dist_pct and player_car_idx < len(car_dist_pct):
                player_pct = car_dist_pct[player_car_idx]
                _car_last_laps_stopped = reader.read_float_array('CarIdxLastLapTime', 64)
                player_last_lap_stopped = (_car_last_laps_stopped[player_car_idx]
                                            if _car_last_laps_stopped and player_car_idx < len(_car_last_laps_stopped) else 0) or 0
                if player_pct is not None and player_pct >= 0:
                    _now2 = time.time()
                    for idx in list(car_stopped_since.keys()):
                        if idx == player_car_idx or idx >= len(car_dist_pct):
                            continue
                        other_pct = car_dist_pct[idx]
                        if other_pct is None or other_pct < 0:
                            continue
                        _stopped_dur = _now2 - car_stopped_since.get(idx, _now2)
                        if _stopped_dur < 2.0:
                            continue
                        pct_diff = other_pct - player_pct  # 正=相手が前方（周回内の位置で判定、周回数は無視）
                        if pct_diff > 0.5: pct_diff -= 1.0
                        elif pct_diff < -0.5: pct_diff += 1.0
                        if pct_diff <= 0:  # 前方でなければ対象外
                            continue
                        # Start直後は自車のLastLapTimeが未成立。そこで警告回路まで
                        # 閉じない。ラップタイムが無い間だけは、停止車が周回の0.15%
                        # 以内かつ自車が走行中という、極近距離の保守的条件で発話する。
                        _has_lap_time = player_last_lap_stopped > 0
                        _sdist = (pct_diff * player_last_lap_stopped
                                  if _has_lap_time else None)
                        _startup_close = (not _has_lap_time
                                          and pct_diff <= 0.0015
                                          and isinstance(_speech_speed, (int, float))
                                          and _speech_speed >= 5.0)
                        if _has_lap_time and _sdist > STOPPED_REARM_SEC:
                            stopped_armed[idx] = True
                        # ★2026-07-19 停止車警告が一度も鳴らない2つの穴を塞ぐ（Yuji: Monza/Interlagosで
                        #   GT3が数台止まってたのに無言＝クレーム）。
                        #   穴1: last_battle_global(15秒)の抑制。接近コールが15秒以内にあると黙る仕様だったが、
                        #        Monzaはマルチクラスが12秒毎に94回鳴っており窓が永久に開かなかった＝構造的に発火不能。
                        #        衝突リスク直結の警告を雑談のクールダウンで殺すのは本末転倒なので撤廃。
                        #   穴2: stopped_armed（6秒圏外で一度"武装"が必要）。目の前でスピンした車は遠距離の観測
                        #        履歴が無く永久に武装できない＝一番危ない瞬間に黙る。未警告の車は武装なしでも鳴らす。
                        elif ((_has_lap_time and _sdist <= STOPPED_WARN_SEC) or _startup_close) and (stopped_armed.get(idx, False) or idx not in stopped_warned):
                            _lastw = stopped_warned.get(idx, 0)
                            if _now2 - _lastw > 20:
                                # P0 hazard invalidates any older P4 gap sentence
                                # waiting behind the workload gate.  Warm the
                                # gap baseline again only after the field has
                                # settled; do not follow "stopped car" with a
                                # now-irrelevant number.
                                gap_call_policy.suppress(_now2, 8.0)
                                _invalidate_gap_live_context('stopped_ahead')
                                # ★2026-08-30 修正2：反射イベントは identity と
                                #   観測時刻を必ず持つ。desktop 側が期限・順序・
                                #   訂正保留を判定するための最小の材料。
                                #   track_side は SDK から確実に取れないので送らない
                                #   （取れない側を推測で作らない＝発話でも省く）。
                                # 316：発火は距離で判定し、秒数は相対秒差がある時だけ言う（距離換算は言わない）。
                                _srel = relative_gap_mod.relative_gap_s(
                                    player_car_idx, idx, _rel_est_times, car_dist_pct, car_class_est_map)
                                _ssec = round(-_srel, 1) if _srel is not None and _srel < 0 else None
                                _publish_or_stage({'type': 'radio', 'trigger': 'stopped_ahead',
                                    'delta': _ssec,
                                    'car_idx': idx,
                                    'car_number': car_number_map.get(idx),
                                    'distance': round(_sdist, 1) if _has_lap_time else None,
                                    'gap_source': 'sdk_est_time' if _ssec is not None else None,
                                    'stopped_timestamp': round(car_stopped_since.get(idx, _now2), 3),
                                    'source_timestamp': round(_now2, 3),
                                    'session_time': round(_session_time_now, 3)
                                    if isinstance(_session_time_now, (int, float)) else None,
                                    'message': ('Stopped car ahead, ' + _fmt_gap(_ssec) + '.'
                                                if _ssec is not None else 'Stopped car ahead. Caution.')})
                                stopped_armed[idx] = False
                                stopped_warned[idx] = _now2
                                last_battle_global = _now2


            _same_class_main = set()  # ★R2：下のstandings_gapsブロックからも参照するため、分岐の外で既定値を持つ
            if car_f2_times and player_car_idx < len(car_f2_times):
                player_time     = car_f2_times[player_car_idx]
                player_last_lap = car_last_laps[player_car_idx] if car_last_laps else 0
                now = time.time()
                # ⚠️接近判定(バトル/危険/停止車)は EstTime(コース上位置)で車間を測る。
                #   F2Timeは練習/予選だと各車の自己ベスト差になり、実際の車間と無関係(8秒/15秒等の
                #   デタラメ警告の原因・2026/7/7 Yuji指摘)。EstTime差なら全セッションで正しい車間。
                player_est = car_est_times[player_car_idx] if (car_est_times and player_car_idx < len(car_est_times)) else None
                # クラス内順位（車の識別をゼッケンでなく「クラス名+順位」で言うため・Yuji方針2026-07-14）
                car_class_pos_arr = reader.read_int_array('CarIdxClassPosition', 64)

                # ★2026-07-21 Codex指示R2：同クラス集合はclass_map.evaluate_class_map経由でfail-closed。
                #   CarIdxClassPositionの値そのもの(順位番号)は使わず、「値がある＝アクティブな車」の
                #   判定だけに使う（クラスごとに1,2,3...と重複するため、順位番号から所属クラスは
                #   推測できない＝Codex指示）。旧実装のother_class==player_class_idは、両者が
                #   ClassID不明(-1)の時に誤って「同クラス」と判定する穴があった。
                _active_main = set(i for i, v in enumerate(car_class_pos_arr or []) if v and v > 0)
                _class_map_result = class_map.evaluate_class_map(_active_main, player_car_idx, car_class_map)
                _same_class_main = _class_map_result['same_class_car_idxs'] or set()

                for idx, f2_time in enumerate(car_f2_times):
                    if idx == player_car_idx or f2_time <= 0:
                        continue
                    # ★同一周回の車同士でしか接近判定しない（上のnearest_gapブロックと同じ理由・
                    #   2026-07-12実走で発覚したEstTimeの周回またぎ誤検知対策）。
                    if car_laps_all and lap is not None and idx < len(car_laps_all) and car_laps_all[idx] != lap:
                        continue
                    # ※前後ギャップ(nearest_ahead/behind_gap)は上のCarIdxEstTimeブロックで計算済み。
                    #   このループはバトル/接近/停止車検知に使う。車間はEstTime差で測る。
                    other_est = car_est_times[idx] if (car_est_times and idx < len(car_est_times)) else None
                    if not player_est or player_est <= 0 or not other_est or other_est <= 0:
                        continue  # コース上位置が不明な車は接近判定しない（誤警告防止）
                    _d = other_est - player_est  # 負=前方, 正=後方

                    # ピット/ガレージの車は完全除外（接近警告を出さない）
                    if car_on_track:
                        surf = car_on_track[idx]
                        if surf not in (2, 3):  # 2=ApproachingPits, 3=OnTrack のみ対象
                            continue

                    # コース上の車間（EstTime差）。プラス=相手が後方、マイナス=相手が前方。
                    delta = _d
                    # 316：閾値と発話に使う秒差は一つ（相対秒差）。無い時は秒数のコールをしない。
                    _rgap = relative_gap_mod.relative_gap_s(
                        player_car_idx, idx, _rel_est_times,
                        _rel_dist_pct, car_class_est_map)
                    est_time = f2_time  # 後続コードの互換性のため（未使用でも残す）

                    other_rel   = car_relspeed_map.get(idx, 0)

                    # ── マルチクラス(速いクラス)接近警告は、このループの外で別ロジックに移設 ──
                    #   （EstTime差はクロスクラスで狂うため、LapDistPct物理ギャップで測り直す。下記参照）

                    # ── 危険ドライバー警告（低iRating/低SR、前後どちらも）──────────
                    # Yuji方針：バトル警告と同じタイミング(0.55→0.3の急接近で1回だけ)に乗せる。
                    other_irating = car_irating_map.get(idx, 0)
                    other_sr = car_sr_map.get(idx)
                    # ★2026-07-19 Yuji方針：最低ラインを下げて"本当に危ない相手"だけに絞る
                    #   （旧 iR<1500 / SR<=2.5 は広すぎて鳴りすぎた）。SR2.0以下・iR1300以下。
                    is_risky = (0 < other_irating <= 1300) or (other_sr is not None and 1.0 <= other_sr <= 2.0)
                    # ★同時に「直前＆直後の1台だけ」に限定（同クラスでクラス順位が隣接）。
                    #   離れた順位の危険ドライバーまで拾うと結局うるさくなる＝Yuji方針「少ない方がいい」。
                    _dpos_pre = (car_class_pos_arr[idx] if (car_class_pos_arr and idx < len(car_class_pos_arr)) else None)
                    _adjacent = (idx in _same_class_main and _dpos_pre is not None
                                 and class_pos is not None and abs(_dpos_pre - class_pos) == 1)
                    if is_risky and _adjacent and not in_start_rush and idx not in danger_ever_warned:
                        # 危険ドライバーは早めの安全予告なので3秒圏内で1回（バトルの0.3秒より広い）
                        # ⚠️このドライバーへの警告はセッション中1回のみ(danger_ever_warned)。
                        # 再武装方式だとギャップが4秒→3秒を何度も往復するだけで同じ相手に何度も鳴ってしまい
                        # 鬱陶しい(Yuji実走指摘・2026/7/5)。同一車には二度と警告しない。
                        adist = abs(delta)
                        if adist > 4.0:
                            ahead_armed[idx] = True
                        elif adist <= 3.0 and ahead_armed.get(idx, False):
                            last_warn = danger_warned.get(idx, 0)
                            if now - last_warn > 20:
                                reason = 'SR ' + str(other_sr) if (other_sr is not None and other_sr <= 2.5) else 'iR ' + str(other_irating)
                                # ゼッケンが取れてれば認識度アップのため文言に含める(Yuji方針・2026/7/14)。
                                # 無ければ黙って省略(ゼッケン無し表記で捏造しない)。
                                num = car_number_map.get(idx)
                                car_tag = (' car #' + num) if num else ''
                                # ★2026-07-19 前後判定：同クラスはクラス順位で確定（EstTime符号反転の根絶）。
                                #   別クラスは物差し(LapDistPct)の符号がコード内で未確定なためEstTime差のまま暫定とし、
                                #   下の診断ログで実走の実値を残す→次ラウンドで別クラス方向も確定させる。
                                _dpos = (car_class_pos_arr[idx] if (car_class_pos_arr and idx < len(car_class_pos_arr)) else None)
                                _same_cls = (idx in _same_class_main)
                                if _same_cls and _dpos is not None and class_pos is not None:
                                    _behind = _dpos > class_pos          # 順位が下＝後方（真実・符号推測不要）
                                else:
                                    _behind = delta > 0                  # 別クラス：暫定（EstTime）
                                # 診断：番号/SR/iR紐付け＋前後の物差し食い違い（EstTime vs クラス順位）を残す
                                _est_dir = 'behind' if delta > 0 else 'ahead'
                                _pos_dir = ('behind' if _dpos > class_pos else 'ahead') if (_same_cls and _dpos is not None and class_pos is not None) else 'n/a'
                                log("DANGER fire idx=%s #%s SR=%s iR=%s clsP=%s myP=%s sameCls=%s EstTime=%s pos=%s -> %s (reason:%s)"
                                    % (idx, num, other_sr, other_irating, _dpos, class_pos, _same_cls, _est_dir, _pos_dir,
                                       'behind' if _behind else 'ahead', reason))
                                # ★2026-07-19 反射テンプレ→LLM判断へ卒業。旧文言は「気をつけろ」の命令調で
                                #   Yujiの「命令口調をやめる」方針に反していた（実走ログで4回発話）。
                                #   危険予告は数秒かけて接近する＝判断の"間"がある。セッション中1台1回のまま。
                                _judge_llm_gate('danger', judge_llm_call_times, time.time(), judge_llm_skip_log_last)  # 安全直結＝常にTrue。計測のためだけに通す
                                _publish_or_stage({'type': 'judge_call', 'kind': 'danger', 'target_car_idx': idx,
                                    'behind': bool(_behind),
                                    'gap': round(abs(_rgap), 1) if _rgap is not None else None,
                                    'reason': reason, 'car_number': num})
                                ahead_armed[idx] = False
                                danger_warned[idx] = now
                                danger_ever_warned.add(idx)
                                last_battle_global = now

                    # ── 同クラス：後ろが"急接近した瞬間"だけ1回警告（連呼しない）──────────
                    # 前方の車は離れても迫っても見えてるので黙る（Yuji方針）。
                    # 後ろは死角。一度クリア(>3.0=本当に引き離した)だった車が接近(<=0.3)した最初の1回だけ「後ろ注意」。
                    # ⚠️再武装の閾値は元々0.55秒だったが、同じバトルの中で車間が一瞬開閉するだけで
                    #   再発火して連呼になる問題が実走で判明(Yuji指摘・2026/7/14)。「本当に引き離した」と
                    #   言えるレベルまで閾値を上げて、ただの車間の揺らぎでは再武装しないようにした。
                    #   同じ相手が一度クリアな状態を経て再接近した場合(＝ミスで下がって終盤また来た等)は
                    #   "再接近"として言い方を変える(battle_ever_warned)。
                    if is_race_session and idx in _same_class_main and not in_start_rush and _rgap is not None and _rgap > 0:
                        if _rgap > 3.0:
                            behind_armed[idx] = True  # 本当に引き離した＝次の接近で警告できる状態に
                        elif _rgap <= 0.3 and behind_armed.get(idx, False):
                            if True:   # 抑制はディレクターが一元管理（旧last_battle_globalの自前ゲートは撤去）
                                other_last_lap = car_last_laps[idx] if car_last_laps else 0
                                pace_diff = (other_last_lap - player_last_lap
                                             if other_last_lap > 0 and player_last_lap > 0 else 0)
                                is_repeat = idx in battle_ever_warned
                                num = car_number_map.get(idx)
                                car_tag = (' car #' + num) if num else ''
                                again_tag = ' again' if is_repeat else ''
                                # ★2026-07-19 LLM判断層へ：後方急接近を"完成文"でなく"判断候補"として送る。
                                #   「後ろのバトルでも自分に迫った時だけ・文脈で言うか黙るか」をAIが決める(Yuji定義)。
                                #   前後はクラス順位で確認（EstTime符号事故の防止）。位置が前方＝誤検知なら送らない。
                                _bpos = car_class_pos_arr[idx] if (car_class_pos_arr and idx < len(car_class_pos_arr)) else None
                                _pos_says_ahead = (_bpos is not None and class_pos is not None and _bpos < class_pos)
                                if not _pos_says_ahead:
                                    # ★2026-07-23 Codex再指摘 P1：段階消費(behind_armed=False等)は
                                    #   ゲート通過時のみ行う。間引きで送れなかったcandidateを
                                    #   永久消失させない＝予算復活後に最新状態でリトライされる。
                                    if _judge_llm_gate('battle', judge_llm_call_times, time.time(), judge_llm_skip_log_last):
                                        # ★v3 Codex P1：DISPATCHED のみ段階消費。HELD/DROPPED は消費しない。
                                        #   HELD は将来 flush_radio() が送るが judge_call は
                                        #   GATEABLE_TRIGGERS に含まれないため実際は HELD にならない。
                                        _br = _publish_or_stage({'type': 'judge_call', 'kind': 'battle', 'target_car_idx': idx,
                                                'gap': round(_rgap, 1), 'faster': bool(pace_diff < -1.5),
                                                'pace': round(abs(pace_diff), 2), 'repeat': is_repeat,
                                                'car_number': num, 'class_pos': _bpos,
                                                'message': 'Behind' + car_tag + again_tag + '. ' + _fmt_gap(_rgap) + '.'})
                                        if _br == BROADCAST_DISPATCHED:
                                            behind_armed[idx] = False   # 1回判断に回したら再武装まで黙る
                                            battle_ever_warned.add(idx)
                                            last_battle_global = now

                    # ── 段階的キャッチアップ/ディフェンスコール（2026-07-14 Yuji設計→同日実走で再調整）──
                    # 単純な車間だけでなく「本当に追いつけそうか」をペース差(pace_diff)で判定してから、
                    # 10→7→3→1.5秒の閾値を跨いだ最初の瞬間だけ1回鳴らす。
                    # ⚠️実走(IMSA Fixed)で1レース59回発火の大惨事が判明・2点を修正:
                    #   ①別クラス車も対象にしてたため、既存のmulticlass_approaching/imminentと完全に重複
                    #     (GTPが専用の仕組みを差し置いてこっちで発火してた)。同クラス限定に変更。
                    #   ②再武装の閾値(10秒で仕切り直し)が敏感すぎて、パックレースで車間が9〜11秒を
                    #     うろつくたびに何度も再発火。15秒まで引き離すまで待つよう変更(battle_behindと同じ教訓)。
                    # あと「後方7.3秒でミラー確認」のような、実際の緊急度と釣り合わないアドバイスも指摘された。
                    # 遠い段階(10/7秒)は数字だけ、行動の指示(ミラー確認・仕掛けろ)は1.5秒以下でのみ言う。
                    # ⚠️③自分のクラス内順位から見て「隣の順位」の車だけを対象にする(Yuji方針・2026-07-14再調整)。
                    #   同じクラスで車間閾値内の車全部を追跡すると、パックレースで複数台が同時に
                    #   引っかかって「乱れ打ち」になる。隣の順位＝実質的に一番意味のあるライバルなので
                    #   これ1台に絞れば粒度も自然に落ち着く。識別もゼッケンでなく「クラス名+順位」に統一
                    #   (例:GT3 1位)——ゼッケンは覚えにくいが順位は文脈的にすぐ分かるとの指摘。
                    other_cls_pos = car_class_pos_arr[idx] if car_class_pos_arr and idx < len(car_class_pos_arr) else None
                    is_adjacent_rival = (other_cls_pos is not None and class_pos is not None
                                          and other_cls_pos in (class_pos - 1, class_pos + 1))
                    if is_race_session and idx in _same_class_main and not in_start_rush and is_adjacent_rival:
                        other_last_lap2 = car_last_laps[idx] if car_last_laps else 0
                        pace_diff2 = (other_last_lap2 - player_last_lap
                                      if other_last_lap2 > 0 and player_last_lap > 0 else None)
                        # 同クラス(GT3同士)の識別は号車=車番号で（Yuji方針2026-07-14夜：クラス名でなく「12号車」）。
                        # 番号が取れなければクラス+順位にフォールバック(捏造しない)。英語は "car #12"。
                        _num2 = car_number_map.get(idx)
                        car_tag2 = ('car #' + _num2 + ', ') if _num2 else (_class_id_txt_en(car_class_name_map.get(idx), other_cls_pos) + ', ')

                        # ★2026-07-19 前後の物差しをEstTimeから「クラス順位そのもの」へ根絶変更。
                        #   Yuji Monza実走で大松が前方#17を「behind」と取り違えた根本原因＝EstTime差(delta)は
                        #   同一ラップ内・S/Fライン跨ぎで符号が反転しうる(gap値がF2Timeへ・マルチクラスがLapDistPctへ
                        #   既に移ったのと同じ病巣)。同クラスの"隣の順位"なら前後の絶対的な真実はクラス順位：
                        #   位置が1つ上(class_pos-1)＝前方＝キャッチアップ、1つ下(class_pos+1)＝後方＝ディフェンス。
                        #   曖昧さゼロ。ギャップ値はレース中のF2Time差(=iRacingダッシュボードと同じ・7/15実走で検証済)。
                        gap = abs(_rgap) if _rgap is not None else None  # 316：F2Time/生EstTime差は数値に使わない
                        _is_ahead_rival = (other_cls_pos == class_pos - 1)  # 順位が1つ上＝前方（真実・符号推測不要）
                        # 診断：前後判定がEstTime(旧)とクラス順位(新)で食い違った瞬間を残す＝根絶の効きを実走で確認
                        _new_dir = 'ahead' if _is_ahead_rival else 'behind'
                        # 順位の前後と相対秒差の前後が食い違う・秒差が無い時は、この車の段階コールをしない。
                        if gap is not None and gap > 0 and (_rgap < 0) != _is_ahead_rival:
                            gap = None
                        _old_dir = 'ahead' if delta < 0 else 'behind'
                        # 間引き：同じ食い違い状態を毎サイクル吐かない（1車につき状態が変わった時だけ1回）
                        if gap is not None and _old_dir != _new_dir and dir_fix_seen.get(idx) != (_old_dir, _new_dir):
                            dir_fix_seen[idx] = (_old_dir, _new_dir)
                            log("DIR FIX: car#%s clsP%s vs myP%s -> EstTime said %s, position says %s (gap %.1f)"
                                % (_num2, other_cls_pos, class_pos, _old_dir, _new_dir, gap))

                        if gap is None:
                            pass
                        elif _is_ahead_rival:  # 相手が前方（順位が1つ上）＝キャッチアップ対象
                            if gap > 15.0:
                                catchup_stage[idx] = 0
                            elif pace_diff2 is not None and pace_diff2 > 0.3:
                                prev_pace = gap_pace_hist.get(('ahead', idx))
                                gap_pace_hist[('ahead', idx)] = pace_diff2
                                confident = prev_pace is not None and prev_pace > 0.3
                                stage = _catchup_stage_of(gap)
                                if stage > catchup_stage.get(idx, 0):
                                    # ★2026-07-19 LLM判断層へ：完成文でなく"判断候補"を送る。AIが言うか黙るか決める。
                                    #   前後はクラス順位ベースの正しい値。messageはLLM失敗時のフォールバック用に残す。
                                    # ★2026-07-23 Codex再指摘 P1：段階消費(catchup_stage[idx]=stage)は
                                    #   ゲート通過時のみ。予算満杯で保留された段階は失われず、予算復活後の
                                    #   次フレームで最新のstageで送り直される（gapが10→7→3と進んだ場合、
                                    #   復活時は最新の段階が最大1回送られる）。
                                    if _judge_llm_gate('catchup', judge_llm_call_times, time.time(), judge_llm_skip_log_last):
                                        # ★v3 Codex P1：DISPATCHED のみ段階消費。
                                        _log_rel_gap_call('catchup', idx, _num2, gap, cur_snum, reader, _source_frame_sequence)
                                        _br = _publish_or_stage({'type': 'judge_call', 'kind': 'catchup', 'target_car_idx': idx, 'stage': stage,
                                                'gap': round(gap, 1), 'car_number': _num2, 'class_name': _norm_class_name(car_class_name_map.get(idx)), 'class_pos': other_cls_pos, 'confident': confident,
                                                'message': 'Ahead, ' + car_tag2 + 'within ' + _fmt_gap(gap) + '.'})
                                        if _br == BROADCAST_DISPATCHED:
                                            catchup_stage[idx] = stage
                                            last_battle_global = now
                        else:  # 相手が後方（順位が1つ下）＝ディフェンス対象
                            if gap > 15.0:
                                defend_stage[idx] = 0
                            elif pace_diff2 is not None and pace_diff2 < -0.3:
                                prev_pace = gap_pace_hist.get(('behind', idx))
                                gap_pace_hist[('behind', idx)] = pace_diff2
                                confident = prev_pace is not None and prev_pace < -0.3
                                stage = _catchup_stage_of(gap)
                                if stage > defend_stage.get(idx, 0):
                                    # ★2026-07-19 LLM判断層へ（上のcatchupと同じ）
                                    # ★2026-07-23 Codex再指摘 P1：段階消費はゲート通過時のみ（catchupと同じ理由）。
                                    if _judge_llm_gate('defend', judge_llm_call_times, time.time(), judge_llm_skip_log_last):
                                        # ★v3 Codex P1：DISPATCHED のみ段階消費。
                                        _log_rel_gap_call('defend', idx, _num2, gap, cur_snum, reader, _source_frame_sequence)
                                        _br = _publish_or_stage({'type': 'judge_call', 'kind': 'defend', 'target_car_idx': idx, 'stage': stage,
                                                'gap': round(gap, 1), 'car_number': _num2, 'class_name': _norm_class_name(car_class_name_map.get(idx)), 'class_pos': other_cls_pos, 'confident': confident,
                                                'message': 'Behind, ' + car_tag2 + 'within ' + _fmt_gap(gap) + '.'})
                                        if _br == BROADCAST_DISPATCHED:
                                            defend_stage[idx] = stage
                                            last_battle_global = now

                # ══ マルチクラス(速いクラス)接近警告 ══
                # ⚠️2026-07-14：EstTimeはクラス毎の想定ラップで秒換算する値でクロスクラスでは狂うため、
                #   クラス非依存の LapDistPct(0-1のコース内位置)差 × 自分のラップタイムで物理車間を測る。
                # ⚠️2026-07-20：符号が逆で「抜かれた車を後方と報告し、迫る車を無視」していた（根治済み）。
                # ★★2026-07-20 ドライバー要求により「1台ずつ叫ぶ」→「クラス単位でまとめる」へ★★
                #   実走で82回発話し、Yuji「その言葉が全部一緒のことを言うから分からない」
                #   「2台続いてる、3台続いてるって言ってくれた方が。回数は君が答えなくていい」
                #   「クラス名を言ってくれた方がいい。GTPとP217では近づいてくる速さが違う」←最高評価
                #   よって：最も近い1台を代表に、同クラスで近接している台数を添えて【1クラス1コール】。
                #   秒数も言う（符号が直り物理ギャップが正しくなったため。以前は不正確なので伏せていた）。
                if car_dist_pct and player_car_idx < len(car_dist_pct) and player_last_lap and player_last_lap > 0:
                    _ppct = car_dist_pct[player_car_idx]
                    _cls_pos_mc = reader.read_int_array('CarIdxClassPosition', 64)
                    # ★2026-07-21 Codex指示R2：自車のClassIDが不明ならマルチクラス判定そのものを
                    #   行わない（"速いクラス"かどうかは自車のクラスが分かって初めて言える）。
                    if _ppct is not None and _ppct >= 0 and player_class_id != -1:
                        _mc_groups = {}     # 実接近中の車だけ。クラス単位の発話候補
                        _mc_delivery_context.clear()
                        _mc_observed_targets = {}
                        _mc_observed_groups = {}  # 後方に存在する全車。stage再武装判定用
                        for _mi in range(len(car_dist_pct)):
                            if _mi == player_car_idx:
                                continue
                            _mcls = car_class_map.get(_mi, -1)
                            _mrel = car_relspeed_map.get(_mi, 0)
                            if _mcls == -1 or _mcls == player_class_id or _mrel <= player_rel_speed:
                                continue  # 速いクラス(別クラス かつ 相対速度が上)のみ
                            # ★2026-07-20 Codexレビュー P1-7：iRacingの 2=approaching pits, 3=on track。
                            #   旧実装は2も許容しており、ピットへ向かう車を「後方から迫る速いクラス」と
                            #   数える可能性があった。安全コールは on-track の車だけを対象にする。
                            if not (car_on_track and _mi < len(car_on_track) and car_on_track[_mi] == 3):
                                continue
                            _opct = car_dist_pct[_mi]
                            if _opct is None or _opct < 0:
                                continue
                            _pd = _opct - _ppct
                            if _pd > 0.5: _pd -= 1.0
                            elif _pd < -0.5: _pd += 1.0
                            # 315（Monza 12/3）：秒差はSDKの推定到達時間から（速いクラスは後ろの車の基準）。
                            #   距離×自分の直前ラップは、SDKの値が無い時だけの代わりにする。正=後方 / 負=前方。
                            _mcgap = relative_gap_mod.relative_gap_s(
                                player_car_idx, _mi, _rel_est_times, car_dist_pct, car_class_est_map)
                            _mc_source = 'sdk_est_time'
                            if _mcgap is None:
                                _mcgap, _mc_source = -_pd * player_last_lap, 'distance_estimate'
                            # ★観測窓は広く、発話は準備6秒/直前3秒。
                            # 出所が変わった標本同士は比べない（出所の切替を接近と読まない）。
                            multiclass_gap_history.pop(
                                (_mi, 'distance_estimate' if _mc_source == 'sdk_est_time' else 'sdk_est_time'), None)
                            if _mcgap <= 0 or _mcgap > MC_OBSERVE_SEC:
                                multiclass_gap_history.pop((_mi, _mc_source), None)
                                continue                       # 前方 or 観測範囲外
                            _cn = _norm_class_name(car_class_name_map.get(_mi)) or 'faster class'
                            _mc_observed_groups.setdefault(_cn, []).append(_mcgap)
                            _mc_observed_targets[(_cn,_mi)]=[_mcgap]
                            _mc_previous = multiclass_gap_history.get((_mi, _mc_source))
                            _approaching, _mc_sample, _mc_reason = evaluate_multiclass_approach(
                                _mc_previous, _mcgap, now)
                            multiclass_gap_history[(_mi, _mc_source)] = _mc_sample
                            _mc_delivery_context[(_cn,_mi)]={'gap':_mcgap,'approaching':_approaching,'source':_mc_source}
                            if _approaching:
                                multiclass_closing_at[_mi] = now
                            elif _mc_reason != 'warming':
                                multiclass_closing_at.pop(_mi, None)
                            _faster_behind.append({'car_idx': _mi, 'class_name': _cn,
                                'gap_s': _mcgap if _mc_source == 'sdk_est_time' else None,
                                'prepare_audio': _mcgap <= MC_PREFETCH_SEC,
                                'closing': now - multiclass_closing_at.get(_mi, -1e9) <= 2.0})
                            if not _approaching:
                                continue                       # 後方でも停止・減速・離脱中なら黙る
                            _closing_rate = None
                            _eta = None
                            if (_mc_previous and len(_mc_previous) == 2
                                    and now > _mc_previous[1]):
                                _closing_rate = ((_mc_previous[0] - _mcgap)
                                                 / (now - _mc_previous[1]))
                                if _closing_rate > 0:
                                    _eta = _mcgap / _closing_rate
                            _mc_groups.setdefault(_cn, []).append({
                                'gap': _mcgap, 'car_idx': _mi,
                                'class_pos': (_cls_pos_mc[_mi]
                                              if _cls_pos_mc and _mi < len(_cls_pos_mc)
                                              else None),
                                'closing_rate': _closing_rate, 'eta': _eta,
                                'source': _mc_source, 'distance_s': -_pd * player_last_lap})

                        _seen_classes = set()
                        for _cn, _candidates in _mc_groups.items():
                            # Primary threat is the car with the shortest measured
                            # catch ETA, not whichever unrelated car owns a nearby
                            # same-class GAP number.
                            _candidates.sort(key=lambda row: (
                                row['eta'] if isinstance(row.get('eta'), (int, float)) else 999999,
                                row['gap']))
                            _gaps = sorted(row['gap'] for row in _candidates)
                            # 316：未報告の段階がある車を代表にする（報告済みの車が先頭でも、次の車の6秒/3秒を落とさない）。
                            _due = _multiclass_due(_cn, _candidates, multiclass_stage)
                            if _due is None:
                                if min(_gaps) <= MC_PREPARE_SEC:
                                    _seen_classes.add(_cn)
                                continue
                            _primary, _stg = _due
                            _near = _primary['gap']
                            _seen_classes.add(_cn)
                            # 316：秒数は相対秒差の時だけ。距離からの推定は接近の確認にだけ使い、数値は渡さない。
                            _numeric = _primary['source'] == 'sdk_est_time'
                            _shape, _clusters = _describe_traffic(_gaps)
                            # 実機で画面と照合するための生の値（秒差の出所を残す）。
                            log('REL GAP CHECK multiclass idx=%s car=%s session_num=%s session_time=%s frame=%s '
                                'source=%s gap=%.2f spoken=%s stage=%d distance_estimate=%.2f '
                                'est_player=%s est_other=%s class_lap_player=%s class_lap_other=%s' % (
                                    _primary['car_idx'], car_number_map.get(_primary['car_idx']), cur_snum,
                                    reader.read_double('SessionTime'), _source_frame_sequence,
                                    _primary['source'], _primary['gap'],
                                    round(_near, 1) if _numeric else None, _stg, _primary['distance_s'],
                                    relative_gap_mod._at(_rel_est_times, player_car_idx),
                                    relative_gap_mod._at(_rel_est_times, _primary['car_idx']),
                                    car_class_est_map.get(player_car_idx), car_class_est_map.get(_primary['car_idx'])))
                            log("MC fire class=%s nearest=%.1fs gaps=%s shape=%s clusters=%s stage=%d"
                                % (_cn, _near, [round(g,1) for g in _gaps], _shape, _clusters, _stg))
                            _publish_or_stage({'type': 'radio', 'trigger': 'multiclass',
                                'stage': _stg, 'class_name': _cn,
                                'delta': round(_near, 1) if _numeric else None, 'count': len(_gaps),
                                'gap_source': _primary['source'],
                                'approach_detected_at_ms': round(now * 1000),
                                'approach_source_frame': _source_frame_sequence,
                                'approach_limit_s': (MC_IMMINENT_SEC if _stg == 2 else MC_PREPARE_SEC) if _numeric else None,
                                'target_car_idx': _primary['car_idx'],
                                'target_car_number': car_number_map.get(_primary['car_idx']),
                                'class_pos': _primary['class_pos'],
                                'closing_rate_s_per_s': (round(_primary['closing_rate'], 3)
                                                         if _numeric and isinstance(_primary.get('closing_rate'), (int, float)) else None),
                                'time_to_reach_s': (round(_primary['eta'], 1)
                                                    if _numeric and isinstance(_primary.get('eta'), (int, float)) else None),
                                'shape': _shape, 'clusters': _clusters,
                                'message': _mc_message_en(_cn, _near if _numeric else None, _gaps, _shape, _clusters, _stg)})
                        # ★2026-07-20 Codexレビュー P1-6：発火(5秒)と再武装が同じ境界に依存しており、
                        #   4.9↔5.1秒を揺れるだけで再発火できた。再武装は8秒超に離れた時だけにする。
                        # Build 245：接近判定が一瞬途切れても、後方8秒以内にまだ存在する限り
                        # stageを保持する。発話候補(_mc_groups)で再武装すると同じstageを連呼する。
        # Observe exactly once per SDK frame, including genuine missing data.
        _mc_approach_latch.observe(_mc_observed_targets,time.time())

        # ── クラス内・任意順位とのギャップ（項目：まーぼー要望「3rd/5thとのギャップ」2026-07-14）──
        # 今までは「直前直後の車」としか比較できず、離れた順位を聞かれると答えられなかった。
        # CarIdxF2Timeはレースセッション中は「リーダーからの遅れ」を表す値(iRacingダッシュボードと同じ)で、
        # 周回数が違う車同士でも(EstTimeと違って)そのまま引き算して正しいギャップになる。
        # なのでレース中のみ、クラス内の全順位について{順位: 自分とのギャップ秒}を作って毎回同送する。
        standings_gaps = None
        standings_by_pos = {}
        competitor_status = []
        overall_leader_gap_s = None
        if is_race_session and player_car_idx >= 0:
            _cls_pos_arr = reader.read_int_array('CarIdxClassPosition', 64)
            _f2_arr = reader.read_float_array('CarIdxF2Time', 64)
            if _cls_pos_arr and _f2_arr and player_car_idx < len(_f2_arr):
                _player_f2 = _f2_arr[player_car_idx]
                if _player_f2 is not None and _player_f2 >= 0:
                    if (overall_leader_idx is not None
                            and overall_leader_idx < len(_f2_arr)
                            and _f2_arr[overall_leader_idx] is not None
                            and _f2_arr[overall_leader_idx] >= 0):
                        # Positive means the official overall leader is behind
                        # the player; negative means ahead, matching competitor
                        # signed-gap semantics.
                        overall_leader_gap_s = round(
                            _f2_arr[overall_leader_idx] - _player_f2, 1)
                    standings_gaps = {}
                    standings_by_pos = {}
                    def _track_progress(idx):
                        if (not car_laps_all or not car_dist_all
                                or idx >= len(car_laps_all) or idx >= len(car_dist_all)):
                            return None
                        raw_lap, pct = car_laps_all[idx], car_dist_all[idx]
                        if (type(raw_lap) is not int or raw_lap < 0
                                or not fixed_target_authority_mod.finite(pct) or not 0 <= pct < 1):
                            return None
                        return raw_lap + pct
                    _own_progress = _track_progress(player_car_idx)
                    for _si, _spos in enumerate(_cls_pos_arr):
                        # ★2026-07-21 Codex指示R2：同クラス判定はfail-closedな_same_class_mainを使う。
                        if not _spos or _spos <= 0 or _si not in _same_class_main:
                            continue
                        if _si >= len(_f2_arr) or _f2_arr[_si] is None or _f2_arr[_si] < 0:
                            continue
                        _signed = round(_f2_arr[_si] - _player_f2, 1)
                        standings_gaps[str(_spos)] = _signed
                        # ★G1：値だけでなく対象車も同じ場所で押さえる。値を後段で
                        #   上書きしつつ idx を放置したのが 8/23 実走の誤数値の原因。
                        # Adjacent-car radio uses the continuously sampled physical
                        # position when available. CarIdxF2Time is still retained for
                        # arbitrary class-position questions, but on long tracks it
                        # can remain unchanged for minutes and must not be narrated as
                        # the current nearest-car gap.
                        # 316：隣の車の秒差は相対秒差だけ。距離換算・F2の差は秒数の代わりにしない（欠ければ秒数なし）。
                        _physical_signed = (relative_gap_mod.relative_gap_s(
                            player_car_idx, _si, _rel_est_times, _rel_dist_pct, car_class_est_map)
                            if _si != player_car_idx else None)
                        standings_by_pos[_spos] = {
                            'car_idx': _si,
                            'signed_gap_s': _physical_signed,
                            'source_kind': 'physical_traffic_gap'}
                        if _si != player_car_idx:
                            _rival_progress = _track_progress(_si)
                            competitor_status.append({
                                'car_idx': _si,
                                'name': car_name_map.get(_si),
                                'track_surface': (car_surface_all[_si] if car_surface_all and _si < len(car_surface_all) else None),
                                'pace_completed_lap': (_clc_arr[_si] if _clc_arr and _si < len(_clc_arr)
                                                       and type(_clc_arr[_si]) is int and _clc_arr[_si] > 0 else None),
                                'progress_delta': (_own_progress - _rival_progress
                                                   if _own_progress is not None and _rival_progress is not None else None),
                                'car_number': car_number_map.get(_si),
                                'class_pos': _spos,
                                # STR-001：この車がピットレーン上か。車ID（car_idx）・同一frame（source_frame_sequence）・観測時刻に
                                # 紐付ける。配列が取れない／範囲外／想定外の値は None（＝不明。「入っていない」ではない）。
                                # Driverの申告はここには入れない（Desktop側の別経路）。
                                'on_pit': (bool(car_on_pitroad_all[_si])
                                           if (car_on_pitroad_all and _si < len(car_on_pitroad_all)
                                               and isinstance(car_on_pitroad_all[_si], (int, bool))
                                               and int(car_on_pitroad_all[_si]) in (0, 1)) else None),
                                'on_pit_frame': ((_race_facts_snapshot or {}).get('source_frame') or {}).get('sequence'),
                                'on_pit_observed_at': round(time.time(), 3),
                                # Positive=behind the player; negative=ahead.
                                'gap_s': round(_f2_arr[_si] - _player_f2, 1),
                                # 316：監視対象の選定と画面照合に使う相対秒差（同じ符号）。無ければ None。
                                'rel_gap_s': relative_gap_mod.relative_gap_s(
                                    player_car_idx, _si, _rel_est_times, _rel_dist_pct, car_class_est_map),
                                'lap': (car_laps_all[_si]
                                        if car_laps_all and _si < len(car_laps_all)
                                        and isinstance(car_laps_all[_si], int)
                                        and car_laps_all[_si] > 0 else None),
                                # iRacing exposes a completed lap for rivals,
                                # not their controls.  This supports a pace
                                # comparison but must never be narrated as a
                                # claim about their braking or steering.
                                'last_lap_s': round(car_last_laps_all[_si], 3)
                                if (car_last_laps_all and _si < len(car_last_laps_all)
                                    and isinstance(car_last_laps_all[_si], (int, float))
                                    and 20 < car_last_laps_all[_si] < 600) else None,
                            })

                    # ── レース中の前後ギャップは F2Time（iRacingダッシュボードと同じリーダー相対）で
                    #    「隣の順位」から取り直す。EstTimeの同一周回フィルターだと接近戦でS/Fライン跨ぎに
                    #    真後ろの車が別周回扱いで弾かれ gap_behind=None が頻発し、値もドライバーのオーバーレイと
                    #    食い違っていた（Yuji 2026-07-15 Monza実走で「0.4じゃなく1.1-1.2だろ」と指摘）。
                    #    レース中はこれで上書き。練習/予選はF2Timeが自己ベスト差になるのでEstTimeのまま。
                    # ★G1（2026-08-25）：値だけを abs() で上書きしていたのをやめる。
                    #   8/23実走で自発コールと質問回答が別の数字になり、対象車idxが
                    #   EstTime時点のまま取り残されていた。値・方向・対象車を同時に
                    #   確定し、順位と物理位置が食い違う時は喋らせない。
                    # 315：同クラス前後の秒差も、画面と同時刻に照合できるよう出所と元の値を10秒ごとに残す。
                    if class_pos and class_pos > 0 and time.time() - rel_gap_log_at >= 10.0:
                        for _side, _near_pos in (('ahead', class_pos - 1), ('behind', class_pos + 1)):
                            _row = standings_by_pos.get(_near_pos)
                            if not _row:
                                continue
                            _ni = _row['car_idx']
                            _sdk = relative_gap_mod.relative_gap_s(
                                player_car_idx, _ni, _rel_est_times, _rel_dist_pct, car_class_est_map)
                            rel_gap_log_at = time.time()
                            log('REL GAP CHECK same_class side=%s idx=%s session_num=%s session_time=%s source=%s '
                                'gap=%s f2_gap=%.2f car=%s frame=%s est_player=%s est_other=%s class_lap_player=%s class_lap_other=%s' % (
                                    _side, _ni, cur_snum, reader.read_double('SessionTime'),
                                    'sdk_est_time' if _sdk is not None else 'unavailable',
                                    _row['signed_gap_s'], _f2_arr[_ni] - _player_f2,
                                    car_number_map.get(_ni), _source_frame_sequence,
                                    relative_gap_mod._at(_rel_est_times, player_car_idx),
                                    relative_gap_mod._at(_rel_est_times, _ni),
                                    car_class_est_map.get(player_car_idx), car_class_est_map.get(_ni)))
                    # 316：実機照合用の比較表示（発話しない）。判定と同じ相対秒差を車番・SDK時刻つきで0.5秒ごとに送る。
                    if class_pos and class_pos > 0 and time.time() - gap_check_sent_at >= 0.5:
                        gap_check_sent_at = time.time()
                        broadcast(_gap_check_event(
                            standings_by_pos, class_pos, car_number_map, _mc_delivery_context,
                            session_num=cur_snum, session_time=reader.read_double('SessionTime'),
                            frame=_source_frame_sequence))
                    if class_pos and class_pos > 0:
                        gap_authority_records, _applied, _gap_traces = (
                            gap_authority.apply_same_class_records(
                                session_key=str(last_session_sig),
                                sampled_at=time.time(),
                                standings_by_pos=standings_by_pos,
                                player_class_position=class_pos,
                                player_class=session_car_class,
                                previous=gap_authority_records))
                        for _t in _gap_traces:
                            log('GAP AUTHORITY: %s not speakable reason=%s idx=%s'
                                % (_t['direction'], _t['reason'], _t['target_car_idx']))
                        if _applied['authoritative']:
                            # ★G4：Race で standings が取れている以上、権威が唯一の出所。
                            #   確認できなかった方向は EstTime の残り値を引き継がない。
                            #   S/F 跨ぎで反転した EstTime 値がそのまま喋られるのを防ぐ。
                            if (nearest_ahead_gap is not None
                                    and _applied['ahead_gap'] is None):
                                log('GAP AUTHORITY: dropping unconfirmed ahead gap '
                                    '(est=%s) — authority did not confirm this poll'
                                    % (nearest_ahead_gap,))
                            if (nearest_behind_gap is not None
                                    and _applied['behind_gap'] is None):
                                log('GAP AUTHORITY: dropping unconfirmed behind gap '
                                    '(est=%s) — authority did not confirm this poll'
                                    % (nearest_behind_gap,))
                            nearest_ahead_gap = _applied['ahead_gap']
                            nearest_ahead_idx = _applied['ahead_idx']
                            nearest_behind_gap = _applied['behind_gap']
                            nearest_behind_idx = _applied['behind_idx']

            # ★G1b（2026-08-25）：この GAP ブロックは**権威レコード確定後**に走る。
            #   以前はここが 390 行前にあり、自発コールだけが EstTime 値を読み、
            #   質問回答（telemetry snapshot）は F2 権威値を読んでいた。同じ poll で
            #   二つの数字が並立し、19:11:59『後ろ3.8秒』と DATA CHECK gapBehind:0.6 の
            #   食い違いになった。_update_gap_live_context() と flush_radio() も一緒に
            #   動かす必要がある（保留中の GAP を旧スナップショットで解放しないため）。
            # Gap reports are information, not a battle instruction.  The
            # physical adjacent-car identity and incident/position epoch are
            # part of the candidate.  A held sentence is revalidated again by
            # flush_radio() immediately before delivery.
            _gap_now = time.time()
            _gap_session_key = (cur_snum, session_track, session_car_model)
            _gap_generation = _update_gap_live_context(
                _gap_session_key, _gap_now,
                nearest_ahead_idx, nearest_behind_idx,
                nearest_ahead_gap, nearest_behind_gap,
                class_pos, incidents)
            # Revalidate and deliver an older held GAP only after this poll's
            # physical neighbour IDs, raw gaps, position and incident epoch
            # have replaced the previous snapshot.
            flush_radio()
            if (is_race_session and session_racing_started and onTrack and not onPit
                    and not in_formation
                    and (nearest_ahead_gap is not None or nearest_behind_gap is not None)):
                _gap_event = gap_call_policy.observe(
                    _gap_session_key, _gap_now,
                    ahead_s=nearest_ahead_gap, behind_s=nearest_behind_gap,
                    ahead_car_idx=nearest_ahead_idx,
                    behind_car_idx=nearest_behind_idx,
                    player_position=class_pos, incident_count=incidents)
                if _gap_event is not None:
                    _gap_event['context_generation'] = _gap_generation
                    # ★G2（2026-08-25）：完成文だけを queue へ渡さない。どの車の
                    #   どちら向きの、いつの値かを一緒に運ぶ。renderer は TTS 開始
                    #   直前にこれで照合し、対象や方向が変われば破棄、値が変われば
                    #   最新値で作り直す。8/23 実走は queue 14,742ms 後に古い
                    #   「前5.5秒」をそのまま再生していた。
                    _auth = (gap_authority_records or {}).get(_gap_event.get('direction'))
                    _gap_event['gap_identity'] = {
                        'session_key': (_auth or {}).get('session_key'),
                        'generation': (_auth or {}).get('generation'),
                        'source_kind': (_auth or {}).get('source_kind'),
                        'direction': _gap_event.get('direction'),
                        'target_car_idx': _gap_event.get('car_idx'),
                        'gap_s': _gap_event.get('gap_s'),
                        'sampled_at': _gap_event.get('observed_at'),
                    }
                    _publish_or_stage({'type': 'radio', 'trigger': 'gap_trend', **_gap_event})

        # ── ライブテレメトリ・スナップショット（数秒おき・エンジニアが実値で答えるため）──
        # これが無いと「順位は？」「燃料残量は？」に推測（捏造）で答えてしまう。実値を脳へ渡す。
        # ※onTrack限定にしない：ピット/ガレージでの直後デブリーフでもデータが古くなり
        #   すぎないよう、走行中でなくても(session接続中は)更新し続ける。
        _pace_anchor_state = relative_gap_mod.observe_lap_anchor(
            _pace_anchor_state,
            scope=(_this_frame_race_instance_id, canonical_mod.PROCESS_EPOCH, cur_snum, player_car_idx)
            if (is_race_session and lifecycle_state == race_lifecycle.RACING
                and _driver_activity_local == driver_activity_mod.ACTIVE) else None,
            now_s=reader.read_double('SessionTime'), own_pct=reader.read_float('LapDistPct'),
            own_lap=_car_idx_lap_completed, own_record=session_laps[-1] if session_laps else None,
            own_ok=onTrack and not onPit, own_position=class_pos, competitors=competitor_status)
        _tnow = time.time()
        if player_car_idx >= 0 and _tnow - last_telem_ts > 3:
            # Phase C driver-facing forecast.  Unlike the entry-edge shadow
            # score, this projects from the player's current track position so
            # 「今入ったら？」 can be answered before committing to pit road.
            _pit_now_forecast = None
            _pit_next_forecast = None
            _battle_context = None
            _pit_option_snapshot = None
            _position_forecasts = None
            _comparison_source = {'race_instance_id':_this_frame_race_instance_id,'session_num':cur_snum,
                'source_frame_sequence':_source_frame_sequence,
                'generated_at_session_s':_race_facts_snapshot['source_frame']['session_time_s'],
                'current_lap':int(lap) if isinstance(lap,(int,float)) else None}
            _pit_now_flags = reader.read_int('SessionFlags') or 0
            _pit_now_caution = 'caution' if (_pit_now_flags & 0xC000) else 'green'
            _pit_now_calibration = pit_loss_calibrator.get_summary(
                session_track, session_car_model, _pit_now_caution, cust_id=build_telemetry_identity_field(info))
            if is_race_session and not onPit and onTrack:
                _pit_now_session_time = reader.read_double('SessionTime')
                _pit_now_last_laps = reader.read_float_array('CarIdxLastLapTime', 64)
                _pit_now_cls_positions = reader.read_int_array('CarIdxClassPosition', 64)
                _pit_now_cars = []
                for _pci in range(64):
                    if _pci == player_car_idx:
                        continue
                    _pit_now_cars.append({
                        'car_idx': _pci,
                        'class_id': car_class_map.get(_pci),
                        'car_number': car_number_map.get(_pci),
                        'class_position': (
                            _pit_now_cls_positions[_pci]
                            if _pit_now_cls_positions
                            and _pci < len(_pit_now_cls_positions)
                            else None),
                        'lap': (car_laps_all[_pci]
                                if car_laps_all and _pci < len(car_laps_all) else None),
                        'lap_dist_pct': (car_dist_all[_pci]
                                         if car_dist_all and _pci < len(car_dist_all) else None),
                        'last_lap_time': (
                            _pit_now_last_laps[_pci]
                            if _pit_now_last_laps and _pci < len(_pit_now_last_laps) else None),
                        'on_pit_road': bool(
                            car_on_pitroad_all[_pci]
                            if car_on_pitroad_all and _pci < len(car_on_pitroad_all)
                            else False),
                    })
                _pit_option_snapshot = {
                        'snapshot_id': 'live:%s:%s' % (
                            cur_snum,
                            round(_pit_now_session_time, 3)
                            if isinstance(_pit_now_session_time, (int, float)) else 'na'),
                        'player_lap': lap,
                        'player_lap_dist_pct': (
                            car_dist_all[player_car_idx]
                            if car_dist_all and player_car_idx < len(car_dist_all) else None),
                        'player_last_lap_time': lapTime or personal_best,
                        'player_class_id': player_class_id,
                        'cars': _pit_now_cars,
                    }
                _pit_now_forecast = pit_exit_forecaster_mod.forecast_pit_now(
                    snapshot=_pit_option_snapshot,
                    calibration=_pit_now_calibration)
                _pit_next_forecast = pit_exit_forecaster_mod.forecast_pit_after_laps(
                    snapshot=_pit_option_snapshot,
                    calibration=_pit_now_calibration,
                    delay_laps=1)
                _position_forecasts = strategy_options_mod.build_position_forecasts(
                    snapshot=_pit_option_snapshot,calibration=_pit_now_calibration,source=_comparison_source)
                if (class_pos is not None and class_pos > 1
                        and _pit_now_cls_positions and _pit_now_last_laps
                        and len(lap_time_hist) >= 3):
                    _ahead_idx = next((idx for idx in _same_class_main
                                       if idx < len(_pit_now_cls_positions)
                                       and _pit_now_cls_positions[idx] == class_pos - 1), None)
                    if (_ahead_idx is not None and _ahead_idx < len(_pit_now_last_laps)):
                        _ahead_last = _pit_now_last_laps[_ahead_idx]
                        _player_samples = sorted(v for v in lap_time_hist[-5:]
                                                 if isinstance(v, (int, float))
                                                 and 20 < v < 900)
                        if (_player_samples and isinstance(_ahead_last, (int, float))
                                and 20 < _ahead_last < 900):
                            _mid = len(_player_samples) // 2
                            _player_median = (_player_samples[_mid]
                                              if len(_player_samples) % 2 else
                                              (_player_samples[_mid - 1]
                                               + _player_samples[_mid]) / 2.0)
                            _battle_context = {
                                # Explicit proof that GAP, pace and rejoin forecasts
                                # were derived from this one telemetry frame.
                                'snapshot_id': _pit_option_snapshot['snapshot_id'],
                                'ahead_car_idx': _ahead_idx,
                                'ahead_car_number': car_number_map.get(_ahead_idx),
                                'ahead_class_position': class_pos - 1,
                                'gap_ahead_s': round(nearest_ahead_gap, 2)
                                if nearest_ahead_gap is not None else None,
                                'player_median_lap_s': round(_player_median, 3),
                                'ahead_last_lap_s': round(_ahead_last, 3),
                                # Positive means our clean median is faster.
                                'player_pace_advantage_s': round(
                                    _ahead_last - _player_median, 3),
                                'player_clean_pace_samples': len(_player_samples),
                            }
                pit_exit_forecast_live = _pit_now_forecast
                pit_exit_forecast_live_at = _pit_now_session_time
                _pit_cycle_outcome = pit_cycle_tracker.observe(
                    session_time=_pit_now_session_time, player_lap=lap,
                    player_on_pit_road=onPit, player_class_position=class_pos,
                    cars=_pit_now_cars, session_finished=(cur_ss >= 5))
                if _pit_cycle_outcome:
                    last_pit_cycle_outcome = _pit_cycle_outcome
                    # ★スライス2：blend が落ち着いた時点の順位こそが「その判断は
                    #   効いたのか」の答え。pit exit 直後の一時的な順位で終えない。
                    _publish_or_stage({'type': 'pit_cycle_outcome',
                               'decision_id': active_decision_id,
                               # ★WO017：blendを観測したframeのrace/session。Desktopは到着時の
                               #   scopeではなくこの発生identityでだけ判断記録へ結合する。
                               'race_instance_id': _this_frame_race_instance_id,
                               'session_num': cur_snum,
                               'bridge_process_epoch': canonical_mod.PROCESS_EPOCH,
                               'outcome': _pit_cycle_outcome})
                    log('PIT CYCLE outcome: ' + json.dumps(
                        _pit_cycle_outcome, ensure_ascii=False, separators=(',', ':')))
            else:
                pit_exit_forecast_live = None
                pit_exit_forecast_live_at = None
            _fuel_strategy_live = (
                dict(fuel_strategy) if isinstance(fuel_strategy, dict) else None)
            if isinstance(_fuel_strategy_live, dict):
                # Conversation handlers must never infer a push clearance from
                # fuel margin alone.  Carry the bridge-owned decision with the
                # same snapshot so a 1.4L finish margin cannot become a false
                # "push" call after current-lap burn is applied twice.
                _fuel_strategy_live['push_allowed'] = bool(fuel_push_authorized)
            _driver_pace_samples = sorted(
                v for v in lap_time_hist[-5:]
                if isinstance(v, (int, float)) and 20 < v < 900)
            _driver_pace_median = None
            if _driver_pace_samples:
                _pace_mid = len(_driver_pace_samples) // 2
                _driver_pace_median = (
                    _driver_pace_samples[_pace_mid]
                    if len(_driver_pace_samples) % 2 else
                    (_driver_pace_samples[_pace_mid - 1]
                     + _driver_pace_samples[_pace_mid]) / 2.0)
            _driver_avg_lap = (
                sum(lap_time_hist) / len(lap_time_hist)
                if lap_time_hist else None)
            _post_stop_fuel_projection = {'available': False,
                                          'reason': 'inputs_unavailable'}
            if (_is_time_race and isinstance(_timed_final_eval, dict)
                    and isinstance(_fuel_strategy_live, dict)
                    and isinstance(_pit_now_calibration, dict)):
                _post_stop_fuel_projection = (
                    fuel_strategy_mod.project_post_stop_fuel_to_finish(
                        leader_time_to_checkered_s=_timed_final_eval.get(
                            'leader_time_to_checkered_s'),
                        driver_time_to_next_sf_s=_timed_final_eval.get(
                            'driver_time_to_next_sf_s'),
                        driver_avg_lap_s=_driver_avg_lap,
                        pit_loss_s=_pit_now_calibration.get(
                            'observed_loss_median_s'),
                        avg_fuel_per_lap_l=_fuel_strategy_live.get(
                            'avg_fuel_per_lap'),
                        effective_capacity_l=session_effective_fuel_capacity_l,
                        reserve_l=_fuel_strategy_live.get('reserve_l', 0.5)))
            if (_fuel_strategy_live is not None and fuel is not None
                    and isinstance(_fuel_strategy_live.get('required_fuel_l'), (int, float))):
                # required_fuel_l was solved at the S/F crossing.  Fuel burned
                # later in the same lap reduces both current fuel and the
                # remaining requirement; recomputing required-current here
                # double-counted that burn and created false repeat-pit calls.
                # A detected refuel changes the available fuel, not the
                # already-authoritative checker projection.  Keep the same
                # leader-clock crossing count and solve the fresh tank against
                # it immediately.  Waiting for another S/F here made a driver
                # who had just left the pits hear "required fuel is unknown"
                # despite an intact final-lap model.
                _evaluated_fuel = _fuel_strategy_live.get('evaluated_fuel_l')
                if (isinstance(_evaluated_fuel, (int, float))
                        and fuel > _evaluated_fuel + 0.2):
                    # B314：周の途中の再評価は、いまの通過回数と周内位置で測る（走り終えた分を二重に数えない）。
                    _post_central, _post_upper = repeat_stop_crossings(
                        is_time_race=_is_time_race,
                        lap_crossings=(_milestone_laps, _lap_finish_upper),
                        fuel_strategy=_fuel_strategy_live, timed_evaluation=_timed_final_eval,
                        current_lap=lap)
                    if not isinstance(_fuel_strategy_live.get('estimated_crossings_to_finish'), int):
                        _post_central = None    # 暫定（時間制でモデル未成立）の値は確定表示に使わない
                    _post_pit_eval = fuel_strategy_mod.evaluate_fuel_to_finish(
                        fuel_level_l=fuel,
                        avg_fuel_per_lap_l=_fuel_strategy_live.get(
                            'avg_fuel_per_lap'),
                        estimated_crossings_to_finish=_post_central,
                        clean_laps_sampled=_fuel_strategy_live.get(
                            'measured_laps_sampled',_fuel_strategy_live.get('clean_laps_sampled')),
                        lifecycle_state=lifecycle_state,
                        previous_band=_fuel_strategy_live.get('fuel_band'),
                        lap_done_pct=reader.read_float('LapDistPct'))
                    if _post_pit_eval.get('available'):
                        _fuel_strategy_live.update({
                            'estimated_crossings_to_finish': _post_central,
                            'laps_remaining_est': _post_central, 'crossings_upper': _post_upper,
                            'amount_reserve_l': fuel_strategy_mod.stop_reserve_l(
                                _fuel_strategy_live.get('avg_fuel_per_lap'), _post_central, _post_upper),
                            'evaluated_lap': int(lap)})
                        _recommendation_sources['fuel_strategy']={'source_frame_sequence':_source_frame_sequence,'session_time_s':_race_facts_snapshot['source_frame']['session_time_s']}
                        _fuel_strategy_live.update({
                            'awaiting_post_pit_s_f': False,
                            'live_post_pit_recalculation': True,
                            # The checker crossing count cannot change until
                            # the next S/F.  Until then fuel and remaining
                            # requirement burn together, so this margin is the
                            # one driver-facing fact; do not manufacture a
                            # splash from a live tank versus stale full-lap
                            # requirement.
                            'post_pit_margin_hold': True,
                            'post_pit_margin_l': _post_pit_eval['margin_l'],
                            # Refuelling invalidates any earlier pace release.
                            # A new release can only come from the normal live
                            # strategy decision after the post-stop state is
                            # observed; a full tank is not a push instruction.
                            'push_allowed': False,
                            'evaluated_fuel_l': round(fuel, 3),
                            'required_fuel_l': _post_pit_eval['required_fuel_l'],
                            'fuel_needed': _post_pit_eval['required_fuel_l'],
                            'margin_l': _post_pit_eval['margin_l'],
                            'reserve_l': _post_pit_eval['reserve_l'],
                            'add_fuel_l': round(max(
                                0.0, -_post_pit_eval['margin_l']), 3),
                            'pit_required': (
                                _post_pit_eval['band']
                                == fuel_strategy_mod.CRITICAL),
                            'fuel_band': _post_pit_eval['band'],
                        })
                        log('FUEL POST-PIT RECALC crossings=%s fuel=%.3f '
                            'required=%.3f margin=%.3f' % (
                                _fuel_strategy_live.get(
                                    'estimated_crossings_to_finish'), fuel,
                                _post_pit_eval['required_fuel_l'],
                                _post_pit_eval['margin_l']))
                        # `_fuel_strategy_live` is rebuilt each telemetry
                        # cadence. Persist this post-stop snapshot so the next
                        # frame does not compare the refuelled tank with the
                        # original pre-stop tank again.
                        fuel_strategy = dict(_fuel_strategy_live)
                    else:
                        # No fresh model: do not invent a post-stop number.
                        _fuel_strategy_live.update({
                            'awaiting_post_pit_s_f': True,
                            'required_fuel_l': None,
                            'fuel_needed': None,
                            'margin_l': None,
                            'add_fuel_l': None,
                            'set_fuel_l': None,
                            'pit_required': False,
                            'fuel_band': 'awaiting_post_pit_s_f',
                        })
                else:
                    _requested_add = max(0.0, float(
                        _fuel_strategy_live.get('add_fuel_l') or 0.0))
                    _max_setting = (int(math.floor(session_effective_fuel_capacity_l))
                                    if isinstance(session_effective_fuel_capacity_l, (int, float))
                                    and session_effective_fuel_capacity_l > 0 else None)
                    # R-B314-12：許可容量が未取得なら設定値を出さない（物理容量を超える量を案内しない）。
                    _set_fuel = refuel_setting_l(_requested_add, _max_setting)
                    _fuel_strategy_live['requested_add_fuel_l'] = round(_requested_add, 3)
                    _fuel_strategy_live['set_fuel_l'] = _set_fuel
                    _fuel_strategy_live['effective_capacity_l'] = session_effective_fuel_capacity_l
                    _fuel_strategy_live['capacity_verified'] = _max_setting is not None
                    _fuel_strategy_live['one_stop_shortfall_l'] = (round(
                        max(0.0, _requested_add - _set_fuel), 3) if _set_fuel is not None else None)
            # Phase D first vertical slice: once clean fuel and finish distance
            # are authoritative, latch Plan A and Plan B from one snapshot.
            # Do not continuously move their target laps with live telemetry.
            # This is the opening-plan contract only.  It is never valid to
            # introduce a fresh "initial" Plan A/B after a completed service:
            # at that point the plan must be recalculated from the post-stop
            # state by the live decision path, not reconstructed from the
            # opening playbook.  The latter produced the 8/13 trace where a
            # lap-7, 22L post-pit state announced a fictional one-litre stop.
            if (not _plan_gate_reason and not _driver_target_constraint and not any(fuel_reference_mod.reference_of(r) for r in _race_strategy_state.plan_records.values() if r.phase in ('active','awaiting_driver')) and strategy_options is None and last_pit_service is None
                    and is_race_session and onTrack and not onPit
                    and isinstance(_fuel_strategy_live, dict)):
                _option_crossings = _fuel_strategy_live.get(
                    'estimated_crossings_to_finish')
                if not isinstance(_option_crossings, int):
                    _option_crossings = _fuel_strategy_live.get(
                        'provisional_laps_to_time_expiry')
                _option_session_time = reader.read_double('SessionTime')
                _candidate_options = strategy_options_mod.build_initial_plans(
                    snapshot_id='initial:%s:%s' % (
                        cur_snum,
                        round(_option_session_time, 3)
                        if isinstance(_option_session_time, (int, float)) else 'na'),
                    current_lap=int(lap) if isinstance(lap, (int, float)) else -1,
                    fuel_level_l=fuel,
                    avg_fuel_per_lap_l=_fuel_strategy_live.get('avg_fuel_per_lap'),
                    clean_laps_sampled=_fuel_strategy_live.get('measured_laps_sampled',_fuel_strategy_live.get('clean_laps_sampled')),
                    crossings_to_finish=_option_crossings,
                    reserve_l=_fuel_strategy_live.get('reserve_l', 0.5),
                    effective_capacity_l=session_effective_fuel_capacity_l,
                    lap_dist_pct=reader.read_float('LapDistPct'),
                    amount_reserve_l=_fuel_strategy_live.get('amount_reserve_l'))
                # Plan A is useful from the first three clean laps.  Plan B
                # remains unavailable until its fuel window opens, but do not
                # withhold the team baseline / future splash horizon until
                # then: a three-hour Chief plan must exist before the first
                # driver change.
                if _candidate_options.get('available'):
                    # WO-020 P0: register/announce only a Plan A target and frozen set that the
                    # BOX authority accepts from this same frame (see align_post_service_target).
                    _candidate_options, _opening_clamp = align_post_service_target(
                        _candidate_options, _wo008_inputs,
                        current_lap=int(lap) if isinstance(lap, (int, float)) else None,
                        snapshot_prefix='initial:')
                    if _opening_clamp:
                        log('OPENING TARGET ALIGNED: ' + json.dumps(
                            _opening_clamp, ensure_ascii=False, separators=(',', ':')))
                    _recommendation_sources['strategy_options']={'source_frame_sequence':_source_frame_sequence,'session_time_s':_race_facts_snapshot['source_frame']['session_time_s']}
                    strategy_options = _candidate_options
                    _options_projection_provenance={}
                    log('STRATEGY OPTIONS ready: ' + json.dumps(
                        strategy_options, ensure_ascii=False, separators=(',', ':')))
                    # ★WO-005 §4.2：initial playbookをLifecycle activeとして登録する
                    #   のは、initial broadcastより前——このframeがPlanのcanonical
                    #   registration frameである。登録が失敗したら旧
                    #   `register_active_plan()`だけを成功させるfallbackは禁止
                    #   （initial発話・active依存consumerもfail-closed）。
                    _initial_selected = strategy_options.get('selected_plan') or 'A'
                    _initial_plan_detail = strategy_options.get(
                        'plan_' + _initial_selected.lower()) or {}
                    _initial_snapshot_id = strategy_options.get('snapshot_id')
                    _initial_options_snapshot = copy.deepcopy(strategy_options)
                    _initial_kwargs = dict(
                        selected_plan=_initial_selected,
                        target_lap=_initial_plan_detail.get('target_lap'),
                        add_fuel_l=_initial_plan_detail.get('add_fuel_l'),
                        set_fuel_l=_initial_plan_detail.get('set_fuel_l'),
                        conditions=None, evidence_snapshot_id=_initial_snapshot_id,
                        options_snapshot=_initial_options_snapshot)
                    _initial_registration_plan = (
                        plan_lifecycle_adapter.classify_active_registration(
                            _race_strategy_state, **_initial_kwargs)
                        if _race_strategy_state is not None else None)
                    _initial_active_record = None
                    if _initial_registration_plan is None:
                        log('PLAN LIFECYCLE INITIAL REGISTRATION SKIPPED: no scope')
                    elif _initial_registration_plan.action == 'reuse':
                        _initial_active_record = plan_lifecycle_mod.active_plan_view(
                            _race_strategy_state)
                    else:
                        _initial_decision_id = plan_lifecycle_adapter.initial_plan_a_decision_id(
                            _race_facts_snapshot['race_instance_id'], _initial_snapshot_id,
                            **_initial_kwargs)
                        if _initial_registration_plan.action == 'register_new':
                            _race_strategy_state, _initial_outcome = (
                                plan_lifecycle_mod.register_plan(
                                    _race_strategy_state, decision_id=_initial_decision_id,
                                    race_instance_id=_race_facts_snapshot['race_instance_id'],
                                    session_num=_race_facts_snapshot['session_num'], phase='active',
                                    current_driver_pit_sequence=driver_pit_sequence,
                                    created_source_frame_sequence=(
                                        _race_facts_snapshot['source_frame']['sequence']),
                                    activation_source_frame_sequence=(
                                        _race_facts_snapshot['source_frame']['sequence']),
                                    **_initial_kwargs))
                        else:  # 'register_replacing'
                            _race_strategy_state, _initial_outcome = (
                                plan_lifecycle_mod.register_active_replacing_plan(
                                    _race_strategy_state, decision_id=_initial_decision_id,
                                    race_instance_id=_race_facts_snapshot['race_instance_id'],
                                    session_num=_race_facts_snapshot['session_num'],
                                    current_driver_pit_sequence=driver_pit_sequence,
                                    created_source_frame_sequence=(
                                        _race_facts_snapshot['source_frame']['sequence']),
                                    activation_source_frame_sequence=(
                                        _race_facts_snapshot['source_frame']['sequence']),
                                    expected_predecessor_decision_id=(
                                        _initial_registration_plan.decision_id),
                                    expected_predecessor_revision=(
                                        _race_strategy_state.plan_records[
                                            _initial_registration_plan.decision_id].revision),
                                    **_initial_kwargs))
                        log('PLAN LIFECYCLE INITIAL REGISTRATION: action=%s status=%s decision_id=%s'
                            % (_initial_registration_plan.action, _initial_outcome.status,
                               _initial_decision_id))
                        _initial_active_record = plan_lifecycle_mod.active_plan_view(
                            _race_strategy_state)
                    if _initial_active_record is not None:
                        active_decision_id = _initial_active_record.decision_id
                        active_decision_plan = plan_lifecycle_adapter.legacy_decision_projection(
                            _initial_active_record)
                    # ★Build 266 Phase E フィックス③：ブリーフィングPlanをビルドした同フレームで
                    #   active_plan を登録する。plan_fuel_authority が no_active_plan へ
                    #   落ちるのは、この登録が遅延／欠落していたのが原因（Build 265既知不具合）。
                    #   ★WO-005：Lifecycle登録が成功した時だけ、その凍結projectionを
                    #   session_race_stateへ渡す——登録失敗時は旧`strategy_options`
                    #   （live）へfallbackしない。
                    if _initial_active_record is not None:
                        _session_race_state = session_race_state_mod.register_active_plan(
                            _session_race_state, plan_id=_initial_active_record.selected_plan,
                            plan_snapshot=plan_lifecycle_adapter.legacy_strategy_options_projection(
                                _initial_active_record),
                            snapshot_id=_initial_active_record.evidence_snapshot_id)
                    # ★2026-09-16 Codex MD#5差戻し：推薦チェーンにも起点を与える
                    #   （最初のrecalculationのpreviousがNoneのまま、latched Plan C目標等の
                    #   連続性が失われないように）。開始時点は推薦=合意なので両方へ書く。
                    _session_race_state = session_race_state_mod.register_recommended_plan(
                        _session_race_state, plan_id=(strategy_options.get('selected_plan') or 'A'),
                        plan_snapshot=strategy_options,
                        snapshot_id=strategy_options.get('snapshot_id'))
                    # ★WO-005 §4.2：Lifecycle登録が失敗した（active recordが無い）frameでは、
                    #   initial発話とactive Plan依存consumerをfail-closedにする——旧
                    #   `register_active_plan()`だけの成功で発話しない。
                    if _initial_active_record is not None:
                        _option_a = strategy_options.get('plan_a') or {}
                        _option_b = strategy_options.get('plan_b') or {}
                        strategy_options_dispatch = _publish_or_stage({
                            'type': 'radio',
                            'trigger': 'initial_strategy_plans',
                            'strategy_options': strategy_options,
                            # R-B314-16：基準案より前に入れる周が無い時は、窓の文を出さない（数値の無い文を話さない。日本語の画面と同じ）。
                            'message': (
                                'Fuel timing comparison. Baseline: pit in %s laps, set %s liters.'
                                % (_option_a.get('target_in_laps'),
                                   _option_a.get('set_fuel_l'))
                                + ((' Undercut window: pit in %s laps and set %s liters. '
                                    'I will call it only after fuel capacity, pace, and rejoin checks.'
                                    % (_option_b.get('target_in_laps'),
                                       _option_b.get('set_fuel_l')))
                                   if _option_b.get('fuel_window_open') else '')),
                        })
                        log('STRATEGY OPTIONS dispatch: snapshot_id=%s result=%s'
                            % (strategy_options.get('snapshot_id'),
                               strategy_options_dispatch))
                    else:
                        log('PLAN LIFECYCLE INITIAL REGISTRATION FAILED: '
                            'initial_strategy_plans broadcast withheld')
            # 決定はFuel Window（Plan Bの最初に容量内で完走分を積める周）の
            # 一周前に行う。ピット入口で初めて考えるのでは遅いので、この周は
            # 協議/ペース維持、次周だけを短いbox callにする。
            # Plan Bが燃料上成立しない場合だけ、Plan Aの一周前を境界にする。
            # rejoin for this lap versus one lap later from one live snapshot.
            # Conditional rival pit-cycle position is never used to select B.
            # R-B314-4: 給油後、節約で届く不足には再停止Planを自動で作らない（Planが無ければBOXも出ない）。
            #   現在の実測値で毎frame判定し、届かなくなったら停止前の数値を使わず再計算してから決める。
            _gate_block = False
            if (isinstance(strategy_options, dict) and strategy_options.get('available')
                    and not strategy_options_decision_sent):
                # B314：停止が必要かは中心予測で判断する。上側は注意と給油量（予備）に使う。
                _gate_crossings, _gate_upper = repeat_stop_crossings(
                    is_time_race=_is_time_race, lap_crossings=(_milestone_laps, _lap_finish_upper),
                    fuel_strategy=_fuel_strategy_live, timed_evaluation=_timed_final_eval,
                    current_lap=lap)
                _repeat_stop_gate, _gate_block, _gate_event = step_repeat_stop_gate(
                    _repeat_stop_gate, hold_repeat_fuel_stop(
                        pit_events_store=_driver_pit_event_store,
                        requirement=_driver_refuel_requirement,
                        race_instance_id=_race_facts_snapshot.get('race_instance_id'),
                        session_num=cur_snum, fuel_level_l=fuel,
                        avg_fuel_per_lap_l=(_fuel_strategy_live or {}).get('avg_fuel_per_lap'),
                        crossings=_gate_crossings,
                        crossings_upper=None,
                        lap_dist_pct=(_wo008_inputs or {}).get('lap_dist_pct'),
                        multi_stop=(latest_endurance_plan or {}).get('multi_stop')),
                    _race_facts_snapshot['source_frame']['session_time_s'])
                if _gate_event == 'held':
                    log('REPEAT STOP HELD: saving reaches the finish after refuel snapshot_id=%s'
                        % strategy_options.get('snapshot_id'))
                elif _gate_event == 'released':
                    _pending_recalculations = queue_recalculation(
                        _pending_recalculations, reason='post_service',
                        dedupe_key='shortfall:%s:%s' % (driver_pit_sequence, lap))
                    log('REPEAT STOP RELEASED: recalculate from current fuel')
            else:
                _repeat_stop_gate = (False, None)
            if (not _plan_gate_reason and not _driver_target_constraint and not any(fuel_reference_mod.reference_of(r) for r in _race_strategy_state.plan_records.values() if r.phase in ('active','awaiting_driver')) and isinstance(strategy_options, dict)
                    and strategy_options.get('available')
                    and not _gate_block
                    and not strategy_options_decision_sent
                    # ★2026-09-16 Codex MD#4差戻し：B/Cは提案してDriver応答を待つ。
                    #   応答が届くまで、まだ確定していない同じ提案を毎frame再送しない。
                    and not strategy_options_proposal_sent
                    and is_race_session and onTrack and not onPit
                    # ★Build 266 Phase E フィックス⑤：ファイナルラップ／チェッカー確定後は
                    #   新規Plan決定を発話しない。
                    and not session_race_state_mod.strategy_speech_blocked(_session_race_state)):
                strategy_options, _post_service_clamp = align_post_service_target(
                    strategy_options, _wo008_inputs, current_lap=int(lap) if isinstance(lap, (int, float)) else None)
                if _post_service_clamp:
                    log('POST SERVICE TARGET ALIGNED: ' + json.dumps(
                        _post_service_clamp, ensure_ascii=False, separators=(',', ':')))
                _decision_a = strategy_options.get('plan_a') or {}
                _decision_b = strategy_options.get('plan_b') or {}
                _window_target = (_decision_b.get('target_lap')
                                  if _decision_b.get('fuel_window_open') else None)
                _decision_target = (_window_target if isinstance(_window_target, int)
                                    else _decision_a.get('target_lap'))
                if (isinstance(_decision_target, int)
                        and isinstance(lap, (int, float))
                        and int(lap) >= max(0, _decision_target - 1)):
                    # ★2026-09-16 Codex MD#3/MD#4差戻し：この呼び出しは`decide_plan_at_target()`
                    #   （本番関数。A/B専用`decide_at_plan_a()`の無条件呼び出しを、Cが
                    #   現在frameの証拠で再検証できた時だけ迂回する）へ集約した。
                    #   詳細は同関数のdocstring。
                    _option_decision = decide_plan_at_target(
                        strategy_options,
                        current_lap=int(lap),
                        current_fuel_l=fuel,
                        avg_fuel_per_lap_l=_fuel_strategy_live.get(
                            'avg_fuel_per_lap') if isinstance(
                                _fuel_strategy_live, dict) else None,
                        pit_now_forecast=_pit_now_forecast,
                        pit_next_lap_forecast=_pit_next_forecast,
                        relative_pace_advantage_s=(
                            (_battle_context or {}).get('player_pace_advantage_s')),
                        options_mod=strategy_options_mod,
                        battle_context=_battle_context,
                        car_on_pitroad_all=car_on_pitroad_all,
                        fuel_save_recent_l_per_lap=session_race_state_mod.recent_median(
                            clean_fuel_per_lap_hist),position_forecasts=_position_forecasts,comparison_source=_comparison_source,
                        fuel_state={'fuel_level_l':fuel,'avg_fuel_per_lap_l':session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
                            'reserve_l':(_fuel_strategy_live or {}).get('reserve_l',0.5),'effective_capacity_l':session_effective_fuel_capacity_l,
                            'crossings_to_finish':(_fuel_strategy_live or {}).get('estimated_crossings_to_finish')
                                or (_fuel_strategy_live or {}).get('provisional_laps_to_time_expiry')})
                    _selected_option = _option_decision.get('selected_plan') or 'A'
                    strategy_options['selected_plan'] = _selected_option
                    strategy_options['decision_reason'] = _option_decision.get('reason')
                    strategy_options['decision_evidence'] = _option_decision
                    strategy_options['position_comparison'] = _option_decision['position_comparison']
                    # ★2026-09-16 Codex MD#4差戻し（P1-2・P1-3）：`build_strategy_decision()`
                    #   （本番関数）が凍結されたplanレコードを作る。'commit'（Plan A、変更なし
                    #   ＝合意往復不要）はここで即座に`active_decision_plan`へ昇格する。
                    #   'propose'（Plan B/C、変更の提案）は`pending_strategy_proposal`として
                    #   保留し、Driverの合意（`strategy_decision_response`コマンド）が届くまで
                    #   `active_decision_id`/`active_decision_plan`を一切更新しない——box call・
                    #   pit outcome・summaryは合意済みのものだけを読む契約を守る。
                    _decision_record = build_strategy_decision(
                        strategy_options, _option_decision, lap=lap, class_pos=class_pos,
                        cur_snum=cur_snum,
                        race_instance_id=resolve_race_instance_id(info, race_instance_fallback_id),
                        battle_context=_battle_context)
                    _decision_plan = _decision_record['plan']
                    # ★2026-09-16 Codex MD#5差戻し（P1）：Driverが同じ内容（Plan・対象周・
                    #   給油量）を既に拒否している時は、毎frame再提案しない
                    #   （拒否済みsignatureが実際に変わるまで沈黙する）。commit(A)は
                    #   対象外——Aは変更提案ではないので拒否という概念自体が無い。
                    _proposal_suppressed = (
                        _decision_record['mode'] == 'propose'
                        and is_signature_declined(
                            declined_plan_signatures,
                            plan_actionable_signature(_decision_plan)))
                    _plan_target = strategy_options.get(
                        'plan_' + _selected_option.lower()) or _decision_a
                    _radio_message = (
                        ('Undercut window next lap. Hold pace this lap; set %s liters.'
                         % _plan_target.get('set_fuel_l'))
                        if _selected_option == 'B' else
                        ('Extending the stint. Save fuel to lap %s; set %s liters.'
                         % (_plan_target.get('target_lap'), _plan_target.get('set_fuel_l')))
                        if _selected_option == 'C' else
                        ('Baseline selected. Hold pace; box on the planned lap, set %s liters.'
                         % _plan_target.get('set_fuel_l')))
                    _decision_dispatch = None
                    if _proposal_suppressed:
                        log('STRATEGY PROPOSAL suppressed (already declined this signature): '
                            + json.dumps(_decision_plan, ensure_ascii=False, separators=(',', ':')))
                    elif _decision_record['mode'] == 'commit':
                        # ★WO-005 §4.2/§4.3/§4.5：`build_strategy_decision()`が
                        #   凍結した`_decision_plan`をLifecycleへ渡す。既存active recordと
                        #   同content（reuse、decision radioのdelivery effectだけ更新）、
                        #   active無し（新規register）、active有り＋差分content
                        #   （register-active+replace atomic transaction）を明示的に分岐する。
                        #   lifecycle registration/replaceが成功した時だけradio dispatchへ進む。
                        _commit_kwargs = dict(
                            selected_plan=_decision_plan['selected_plan'],
                            target_lap=_decision_plan.get('target_lap'),
                            add_fuel_l=_decision_plan.get('add_fuel_l'),
                            set_fuel_l=_decision_plan.get('set_fuel_l'),
                            conditions=_decision_plan.get('conditions'),
                            evidence_snapshot_id=_decision_plan.get('evidence_snapshot_id'),
                            options_snapshot=_decision_plan.get('options_snapshot'))
                        _commit_registration_plan = (
                            plan_lifecycle_adapter.classify_active_registration(
                                _race_strategy_state, **_commit_kwargs)
                            if _race_strategy_state is not None else None)
                        _commit_active_record = None
                        if _commit_registration_plan is None:
                            log('PLAN LIFECYCLE COMMIT SKIPPED: no scope decision_id=%s'
                                % _decision_plan['decision_id'])
                        elif _commit_registration_plan.action == 'reuse':
                            _commit_active_record = plan_lifecycle_mod.active_plan_view(
                                _race_strategy_state)
                        else:
                            _commit_plan_basis = plan_lifecycle_adapter.plan_basis_from_decision(
                                _decision_plan)
                            if _commit_registration_plan.action == 'register_new':
                                _race_strategy_state, _commit_outcome = (
                                    plan_lifecycle_mod.register_plan(
                                        _race_strategy_state,
                                        decision_id=_decision_plan['decision_id'],
                                        race_instance_id=_race_facts_snapshot['race_instance_id'],
                                        session_num=_race_facts_snapshot['session_num'],
                                        phase='active',
                                        current_driver_pit_sequence=driver_pit_sequence,
                                        created_source_frame_sequence=(
                                            _race_facts_snapshot['source_frame']['sequence']),
                                        activation_source_frame_sequence=(
                                            _race_facts_snapshot['source_frame']['sequence']),
                                        plan_basis=_commit_plan_basis, **_commit_kwargs))
                            else:  # 'register_replacing'
                                _commit_predecessor_id = _commit_registration_plan.decision_id
                                _race_strategy_state, _commit_outcome = (
                                    plan_lifecycle_mod.register_active_replacing_plan(
                                        _race_strategy_state,
                                        decision_id=_decision_plan['decision_id'],
                                        race_instance_id=_race_facts_snapshot['race_instance_id'],
                                        session_num=_race_facts_snapshot['session_num'],
                                        current_driver_pit_sequence=driver_pit_sequence,
                                        created_source_frame_sequence=(
                                            _race_facts_snapshot['source_frame']['sequence']),
                                        activation_source_frame_sequence=(
                                            _race_facts_snapshot['source_frame']['sequence']),
                                        expected_predecessor_decision_id=_commit_predecessor_id,
                                        expected_predecessor_revision=(
                                            _race_strategy_state.plan_records[
                                                _commit_predecessor_id].revision),
                                        plan_basis=_commit_plan_basis, **_commit_kwargs))
                            log('PLAN LIFECYCLE COMMIT: action=%s status=%s decision_id=%s'
                                % (_commit_registration_plan.action, _commit_outcome.status,
                                   _decision_plan['decision_id']))
                            _commit_active_record = plan_lifecycle_mod.active_plan_view(
                                _race_strategy_state)
                        if _commit_active_record is None:
                            log('PLAN LIFECYCLE COMMIT FAILED: strategy_plan_decision broadcast '
                                'withheld decision_id=%s' % _decision_plan['decision_id'])
                        else:
                            # ★スライス2：提案時点の根拠をここで確定させる。以降の pit exit /
                            #   blend / session終了 はこの id へ追記するだけで、後から
                            #   「何を根拠に選んだのか」を作り直さない（＝捏造しない）。
                            active_decision_id = _commit_active_record.decision_id
                            active_decision_plan = plan_lifecycle_adapter.legacy_decision_projection(
                                _commit_active_record)
                            log('DECISION opened: ' + json.dumps(
                                active_decision_plan, ensure_ascii=False, separators=(',', ':')))
                            _decision_dispatch = _publish_or_stage({
                                'type': 'radio', 'trigger': 'strategy_plan_decision',
                                'selected_plan': _selected_option,
                                'reason': strategy_options['decision_reason'],
                                'decision_id': active_decision_id,
                                'decision_plan': active_decision_plan,
                                # ★WO-005 §4.6：live `strategy_options`ではなく、
                                #   このLifecycle active recordの凍結projection。
                                'strategy_options': (
                                    plan_lifecycle_adapter.legacy_strategy_options_projection(
                                        _commit_active_record)),
                                'message': _radio_message,
                            })
                            if _decision_dispatch is True or _decision_dispatch == 'DISPATCHED':
                                strategy_options_decision_sent = True
                            # ★Build 266 Phase E フィックス③：ブリーフィング/ライブPlanが決定した瞬間、
                            #   必ず active_plan を同フレームで登録する（no_active_plan 誤爆の根絶）。
                            _prev_active_plan = _session_race_state.get('active_plan')
                            _session_race_state = session_race_state_mod.register_active_plan(
                                _session_race_state, plan_id=_commit_active_record.selected_plan,
                                plan_snapshot=(
                                    plan_lifecycle_adapter.legacy_strategy_options_projection(
                                        _commit_active_record)),
                                snapshot_id=_commit_active_record.evidence_snapshot_id)
                            # ★トリガー⑥：相手のピット／リジョイン予測でPlan選択が変わった時に再計算する。
                            if (_prev_active_plan != _selected_option
                                    and session_race_state_mod.should_recalculate(
                                        _session_race_state, 'rival_pit_or_rejoin_shift',
                                        dedupe_key=_option_decision.get('decision_id'))):
                                # ★Codex差戻し#2：このトリガーだけ別経路で「記録」していると、
                                #   Plan C を含む再評価を通らない。他の6トリガーと同じ待ち行列へ
                                #   積み、下の実行ブロックで同じ入力・同じ手順で再計算する。
                                _pending_recalculations = queue_recalculation(
                                    _pending_recalculations, reason='rival_pit_or_rejoin_shift',
                                    dedupe_key=_option_decision.get('decision_id'))
                    else:
                        # 'propose'：Driverの合意が届くまでactive_decision_id/planは
                        # 更新しない。Desktop側の提案→合意状態機械（`proposePlan`/
                        # `PW_JUDGE`）がこの提案をLunaの発話として扱い、確定後に
                        # `strategy_decision_response`で送り返す。
                        # ★WO-005 §4.4：同content awaiting recordが既にLifecycleにあれば
                        #   （same-identity reconnectで local `pending_strategy_proposal`が
                        #   汎用resetされた後の再送等）それを再利用しdispatch effectだけ
                        #   更新する。content相違時は新規registerする（旧awaiting recordは
                        #   §4.6のtop-up経路／`sync_desktop_strategy_options()`の
                        #   invalidationが別途cancelする——ここでは常に「今、Lifecycleに
                        #   ある唯一のawaiting record」に対して動く）。
                        _propose_kwargs = dict(
                            selected_plan=_decision_plan['selected_plan'],
                            target_lap=_decision_plan.get('target_lap'),
                            add_fuel_l=_decision_plan.get('add_fuel_l'),
                            set_fuel_l=_decision_plan.get('set_fuel_l'),
                            conditions=_decision_plan.get('conditions'),
                            evidence_snapshot_id=_decision_plan.get('evidence_snapshot_id'),
                            options_snapshot=_decision_plan.get('options_snapshot'))
                        _existing_awaiting_record = (
                            plan_lifecycle_adapter.find_awaiting_record_for_signature(
                                _race_strategy_state, **_propose_kwargs)
                            if _race_strategy_state is not None else None)
                        if _existing_awaiting_record is not None:
                            _proposal_record = _existing_awaiting_record
                            log('PLAN LIFECYCLE PROPOSAL REUSED: decision_id=%s'
                                % _existing_awaiting_record.decision_id)
                        elif _race_strategy_state is not None:
                            _propose_plan_basis = plan_lifecycle_adapter.plan_basis_from_decision(
                                _decision_plan)
                            _race_strategy_state, _propose_outcome = (
                                plan_lifecycle_mod.register_plan(
                                    _race_strategy_state,
                                    decision_id=_decision_plan['decision_id'],
                                    race_instance_id=_race_facts_snapshot['race_instance_id'],
                                    session_num=_race_facts_snapshot['session_num'],
                                    phase='awaiting_driver',
                                    current_driver_pit_sequence=driver_pit_sequence,
                                    created_source_frame_sequence=(
                                        _race_facts_snapshot['source_frame']['sequence']),
                                    plan_basis=_propose_plan_basis, **_propose_kwargs))
                            log('PLAN LIFECYCLE PROPOSAL REGISTERED: status=%s decision_id=%s'
                                % (_propose_outcome.status, _decision_plan['decision_id']))
                            _proposal_record = plan_lifecycle_adapter.current_awaiting_record(
                                _race_strategy_state)
                        else:
                            _proposal_record = None
                            log('PLAN LIFECYCLE PROPOSAL SKIPPED: no scope decision_id=%s'
                                % _decision_plan['decision_id'])
                        if _proposal_record is None:
                            log('PLAN LIFECYCLE PROPOSAL FAILED: strategy_plan_proposal '
                                'broadcast withheld decision_id=%s'
                                % _decision_plan['decision_id'])
                        else:
                            # ★2026-09-17 MD#9チェック差戻し（P1-1）：配送試行ごとに一意なID。
                            #   decision_idは同じ周・同じsnapshotなら再提案でも同一になるため、
                            #   これが無いと前の試行への遅延通知が今の提案を壊す。
                            strategy_proposal_dispatch_seq += 1
                            _dispatch_id = '%s#%d' % (_proposal_record.decision_id,
                                                      strategy_proposal_dispatch_seq)
                            pending_strategy_proposal = plan_lifecycle_adapter.legacy_decision_projection(
                                _proposal_record, dispatch_id=_dispatch_id)
                            log('PROPOSAL opened (awaiting driver agreement): ' + json.dumps(
                                pending_strategy_proposal, ensure_ascii=False, separators=(',', ':')))
                            _decision_dispatch = _publish_or_stage({
                                'type': 'radio', 'trigger': 'strategy_plan_proposal',
                                'selected_plan': _selected_option,
                                'reason': strategy_options['decision_reason'],
                                'decision_id': pending_strategy_proposal['decision_id'],
                                'dispatch_id': _dispatch_id,
                                'decision_plan': pending_strategy_proposal,
                                # ★WO-005 §4.6：live `strategy_options`ではなく、
                                #   このLifecycle awaiting recordの凍結projection。
                                'strategy_options': (
                                    plan_lifecycle_adapter.legacy_strategy_options_projection(
                                        _proposal_record)),
                                'message': _radio_message,
                            })
                            if _decision_dispatch is True or _decision_dispatch == 'DISPATCHED':
                                # ★2026-09-17 Codex MD#8差戻し（P1）：DISPATCHEDは
                                #   「WebSocketキューへ入れた」だけで、Driverの耳へ届いた
                                #   証拠ではない。sentは「この提案がチャネルを占有している」
                                #   （＝毎frame再提案しない）意味に留め、提示済みの確定は
                                #   Desktopの'audible'ackを受けた時だけ行う。届かなければ
                                #   `apply_proposal_delivery()`がpending/sentを解除する。
                                strategy_options_proposal_sent = True
                                strategy_proposal_delivery_state = 'inflight'
                    log('STRATEGY OPTIONS decision: snapshot_id=%s selected=%s mode=%s '
                        'suppressed=%s reason=%s decision_id=%s dispatch=%s evidence=%s'
                        % (strategy_options.get('snapshot_id'),
                           _selected_option, _decision_record['mode'], _proposal_suppressed,
                           strategy_options.get('decision_reason'),
                           _option_decision.get('decision_id'),
                           None if _proposal_suppressed else _decision_dispatch,
                           json.dumps(_option_decision, ensure_ascii=False,
                                      separators=(',', ':'))))
            # ★2026-09-16 Codex MD#4差戻し（P1-2）：Desktopから届いたDriver応答（websocket
            #   cmd 'strategy_decision_response'）をここで消費する。`resolve_strategy_proposal()`
            #   （本番関数）が保留中の提案と同じdecision_idの時だけ昇格させ、無関係／
            #   陳腐化した応答は無視する。ここで初めて`active_decision_id`/`active_decision_plan`
            #   が更新される——box call・pit outcome・summaryはこの後だけそれらを読む。
            # ★2026-09-17 Codex MD#8差戻し（P1）：Driver応答より先に配送結果を消費する。
            #   届かなかった提案（drop・precheck stale・voice off・中断）はここで
            #   pending/sentを解除し、条件が現在も有効なら次のdecision-lockが同じ内容を
            #   再提案できるようにする。audibleを受けた時だけ「提示済み」を確定する。
            for _delivery_report in _consume_strategy_delivery_reports():
                (pending_strategy_proposal, strategy_options_proposal_sent,
                 strategy_proposal_delivery_state, _delivery_outcome) = apply_proposal_delivery(
                    pending_strategy_proposal, strategy_options_proposal_sent,
                    strategy_proposal_delivery_state, _delivery_report)
                # ★2026-09-17 Codex MD#9差戻し（P1-1）：Desktopは配送結果もoutboxへ保持し、
                #   ackが返るまで接続復帰のたびに再送する（切断中に発話失敗した提案が
                #   Bridgeへ永久に届かず、inflightのまま固まるのを防ぐ）。報告された
                #   outcomeをそのまま返し、Desktopがそのキーだけを外せるようにする。
                #   適用できなかった場合（stale/no_match）もackする——既に処理済み／
                #   対象外で、再送しても意味が無いことを伝える唯一の手段。
                _publish_or_stage({'type': 'strategy_delivery_ack',
                           'decision_id': _delivery_report.get('decision_id'),
                           'session_num': _delivery_report.get('session_num'),
                           'dispatch_id': _delivery_report.get('dispatch_id'),
                           'outcome': _delivery_report.get('outcome'),
                           'applied': _delivery_outcome,
                           'utterance_id': _delivery_report.get('utterance_id'),
                           'text_hash': _delivery_report.get('text_hash')})
                log('STRATEGY DELIVERY resolved: decision_id=%s reported=%s outcome=%s state=%s'
                    % (_delivery_report.get('decision_id'), _delivery_report.get('outcome'),
                       _delivery_outcome, strategy_proposal_delivery_state))
            _reference_waiting=plan_lifecycle_adapter.current_awaiting_record(_race_strategy_state)
            if (_reference_waiting is not None and fuel_reference_mod.reference_of(_reference_waiting) is not None
                    and (pending_strategy_proposal is None
                         or pending_strategy_proposal.get('decision_id')==_reference_waiting.decision_id
                         and not pending_strategy_proposal.get('dispatch_id')) and not _plan_gate_reason
                    and _reference_dispatch_attempts.get(_reference_waiting.decision_id,0)<3):
                _reference_dispatch_attempts[_reference_waiting.decision_id]=_reference_dispatch_attempts.get(_reference_waiting.decision_id,0)+1
                strategy_proposal_dispatch_seq+=1
                _reference_dispatch='%s#%s'%(_reference_waiting.decision_id,strategy_proposal_dispatch_seq)
                pending_strategy_proposal=plan_lifecycle_adapter.legacy_decision_projection(_reference_waiting,dispatch_id=_reference_dispatch)
                _publish_or_stage({'type':'radio','trigger':'strategy_plan_proposal','selected_plan':'A',
                    'reason':fuel_reference_mod.CONTRACT,'decision_id':_reference_waiting.decision_id,'dispatch_id':_reference_dispatch,
                    'decision_plan':pending_strategy_proposal,'strategy_options':plan_lifecycle_adapter.legacy_strategy_options_projection(_reference_waiting),
                    'message':'Provisional personal fuel reference proposal.'})
            for _decision_response in _consume_strategy_decision_responses():
                _reference_response_record=(_race_strategy_state.plan_records.get(_decision_response.get('decision_id')) if _race_strategy_state else None)
                _response_reference=fuel_reference_mod.reference_of(_reference_response_record)
                if _response_reference is not None:
                    _response_inputs=fuel_reference_mod.inputs_for_record(_reference_response_record,_wo008_inputs,_fuel_reference_current,canonical_mod.PROCESS_EPOCH)
                    _response_validation=fixed_target_authority_mod.evaluate(_response_inputs,_reference_response_record.target_lap,frozen_set=_reference_response_record.set_fuel_l)
                    _response_expired=_fuel_reference_current['session_time_s']-_response_reference['created_session_time_s']>=30
                    if _decision_response.get('accepted') is True and (_response_expired or not _response_validation.get('available')):
                        _race_strategy_state,_=plan_lifecycle_mod.cancel_plan(_race_strategy_state,decision_id=_reference_response_record.decision_id,reason='reference_changed_before_consent')
                        pending_strategy_proposal=None
                        _publish_or_stage({'type':'strategy_decision_ack','decision_id':_decision_response.get('decision_id'),'session_num':_decision_response.get('session_num'),'dispatch_id':_decision_response.get('dispatch_id'),'outcome':'held','reason':'reference_expired' if _response_expired else _response_validation.get('reason')})
                        continue

                # Same-process proposal acceptance is preserved across an SDK
                # gap, but its old record remains held by the BOX execution
                # fence. Acceptance does not prove an unobserved pit absent.
                # WO-019: a pending Driver early-pit declaration cancelled every awaiting
                # proposal; a late response to one resolves to its terminal (no_match/stale).
                if (_plan_gate_reason and _plan_gate_reason not in ('sdk_gap_execution_unverified', 'driver_early_pit_declared')) or _driver_target_constraint:
                    _publish_or_stage({'type': 'strategy_decision_ack',
                               'decision_id': _decision_response.get('decision_id'),
                               'session_num': _decision_response.get('session_num'),
                               'dispatch_id': _decision_response.get('dispatch_id'),
                               'outcome': 'held', 'reason': _plan_gate_reason or 'driver_target_constraint'})
                    log('PLAN ACCEPT HELD: frame=%s decision_id=%s reason=%s'
                        % (_source_frame_sequence, _decision_response.get('decision_id'),
                           _plan_gate_reason))
                    continue
                (pending_strategy_proposal, _promoted_plan, _resolve_outcome,
                 _declined_signature) = resolve_strategy_proposal(
                    pending_strategy_proposal, _decision_response)
                strategy_options_proposal_sent = pending_strategy_proposal is not None
                if pending_strategy_proposal is None:
                    strategy_proposal_delivery_state = None
                # ★2026-09-17 Codex MD#8差戻し（P1）：Desktopは応答をoutboxへ保持し、
                #   ack が返るまで再送する（切断中に確定した合意を失わないため）。
                #   受理・拒否だけでなくstale/no_matchもackする——Bridgeが既に
                #   処理済み（＝再送しても意味が無い）ことをDesktopへ伝える唯一の手段。
                #   同じdecision_idの重複応答は2回目以降no_matchとなり冪等。
                _publish_or_stage({'type': 'strategy_decision_ack',
                           'decision_id': _decision_response.get('decision_id'),
                           'session_num': _decision_response.get('session_num'),
                           'dispatch_id': _decision_response.get('dispatch_id'),
                           'outcome': _resolve_outcome})
                if _resolve_outcome == 'declined':
                    # ★2026-09-16 Codex MD#5差戻し（P1）：拒否された内容（Plan・対象周・
                    #   給油量）を覚え、次frameに同じ内容を毎frame再提案しない。
                    declined_plan_signatures = remember_declined_signature(
                        declined_plan_signatures, _declined_signature)
                    # ★WO-005 §4.4：Driver declineはLifecycle awaiting recordを
                    #   `cancel_plan(reason='driver_declined')`でterminal化する。
                    _declined_decision_id = (
                        _decision_response.get('decision_id')
                        if isinstance(_decision_response, dict) else None)
                    if (_race_strategy_state is not None
                            and isinstance(_declined_decision_id, str)
                            and _declined_decision_id in _race_strategy_state.plan_records):
                        _race_strategy_state, _decline_outcome = plan_lifecycle_mod.cancel_plan(
                            _race_strategy_state, decision_id=_declined_decision_id,
                            reason='driver_declined')
                        log('PLAN LIFECYCLE PROPOSAL DECLINED: status=%s decision_id=%s'
                            % (_decline_outcome.status, _declined_decision_id))
                if _resolve_outcome == 'accepted' and isinstance(_promoted_plan, dict):
                    # ★WO-005 §4.4/§4.5：active predecessorが無いacceptedは既存
                    #   `activate_plan()`を唯一のawaiting->active入口とする。active
                    #   predecessorがある（B/C accepted while A active）acceptedは
                    #   `activate_replacing_plan()`のatomic置換transactionだけを使う
                    #   （`cancel_plan(); activate_plan()`のような部分成功を許す
                    #   逐次公開は行わない）。
                    _accept_decision_id = _promoted_plan.get('decision_id')
                    _accept_record = (
                        _race_strategy_state.plan_records.get(_accept_decision_id)
                        if _race_strategy_state is not None else None)
                    _accepted_active_record = None
                    if _accept_record is None:
                        log('PLAN LIFECYCLE ACCEPT SKIPPED: unknown decision_id=%s'
                            % _accept_decision_id)
                    elif _race_strategy_state.active_plan_id is None:
                        _race_strategy_state, _accept_outcome = plan_lifecycle_mod.activate_plan(
                            _race_strategy_state, decision_id=_accept_decision_id,
                            expected_record_revision=_accept_record.revision,
                            current_driver_pit_sequence=driver_pit_sequence,
                            activation_source_frame_sequence=(
                                _race_facts_snapshot['source_frame']['sequence']))
                        log('PLAN LIFECYCLE ACCEPT ACTIVATED: status=%s decision_id=%s'
                            % (_accept_outcome.status, _accept_decision_id))
                        _accepted_active_record = plan_lifecycle_mod.active_plan_view(
                            _race_strategy_state)
                    else:
                        _accept_predecessor_id = _race_strategy_state.active_plan_id
                        _race_strategy_state, _accept_outcome = (
                            plan_lifecycle_mod.activate_replacing_plan(
                                _race_strategy_state,
                                predecessor_decision_id=_accept_predecessor_id,
                                expected_predecessor_revision=(
                                    _race_strategy_state.plan_records[
                                        _accept_predecessor_id].revision),
                                successor_decision_id=_accept_decision_id,
                                expected_successor_revision=_accept_record.revision,
                                current_driver_pit_sequence=driver_pit_sequence,
                                activation_source_frame_sequence=(
                                    _race_facts_snapshot['source_frame']['sequence'])))
                        log('PLAN LIFECYCLE ACCEPT REPLACED: status=%s decision_id=%s '
                            'predecessor=%s'
                            % (_accept_outcome.status, _accept_decision_id,
                               _accept_predecessor_id))
                        _accepted_active_record = plan_lifecycle_mod.active_plan_view(
                            _race_strategy_state)
                    if _accepted_active_record is None:
                        log('PLAN LIFECYCLE ACCEPT FAILED: active_decision_plan not promoted '
                            'decision_id=%s' % _accept_decision_id)
                    else:
                        active_decision_id = _accepted_active_record.decision_id
                        active_decision_plan = plan_lifecycle_adapter.legacy_decision_projection(
                            _accepted_active_record)
                        strategy_options_decision_sent = True
                        _prev_active_plan = _session_race_state.get('active_plan')
                        _session_race_state = session_race_state_mod.register_active_plan(
                            _session_race_state, plan_id=_accepted_active_record.selected_plan,
                            plan_snapshot=(
                                plan_lifecycle_adapter.legacy_strategy_options_projection(
                                    _accepted_active_record)),
                            snapshot_id=_accepted_active_record.evidence_snapshot_id)
                        if (_prev_active_plan != _accepted_active_record.selected_plan
                                and session_race_state_mod.should_recalculate(
                                    _session_race_state, 'rival_pit_or_rejoin_shift',
                                    dedupe_key=_accepted_active_record.decision_id)):
                            _pending_recalculations = queue_recalculation(
                                _pending_recalculations, reason='rival_pit_or_rejoin_shift',
                                dedupe_key=_accepted_active_record.decision_id)
                log('STRATEGY DECISION RESPONSE resolved: decision_id=%s outcome=%s'
                    % (_decision_response.get('decision_id'), _resolve_outcome))
            # ★Build 266 Codex差戻し#2：待ち行列に積まれた再計算を、ここで実行する。
            #   この位置は fuel_strategy / _fuel_strategy_live / ピットリジョイン予測が
            #   全て今フレームの値に更新された後である。トリガーが立った場所（損傷検出・
            #   ドライバー申告・燃費/ペース乖離・クリーン3周）より後なので、再計算は
            #   常に最新の権威データを入力に使う。
            #   ここで実際に Plan A/B/C を組み直し、選び直し、active_plan を更新する。
            if _pending_recalculations and _driver_target_constraint:
                _constraint_record = plan_lifecycle_mod.active_plan_view(_race_strategy_state)
                _constraint_recalc = fixed_target_authority_mod.evaluate(
                    _wo008_inputs,_constraint_record.target_lap,frozen_set=_constraint_record.set_fuel_l)
                log('DRIVER TARGET RECALC: '+json.dumps(_constraint_recalc,ensure_ascii=False))
                _pending_recalculations = []
            if _pending_recalculations and not _plan_gate_reason:
                # ── Plan C の成立条件を実測から導く ──────────────────────
                # ★2026-09-16 Codex MD#4差戻し：`derive_plan_c_live_conditions()`
                #   （本番関数）へ集約した。decision-lock直前の再検証（下）と
                #   同じ関数を呼ぶ——重複実装で片方だけ直し忘れることを防ぐ。
                _plan_c_live = derive_plan_c_live_conditions(
                    battle_context=_battle_context, car_on_pitroad_all=car_on_pitroad_all,
                    pit_now_forecast=_pit_now_forecast, pit_next_lap_forecast=_pit_next_forecast)
                _recalc_rival_pitted = _plan_c_live['rival_pitted_first']
                _recalc_clean_air = _plan_c_live['clean_air']
                _recalc_rejoin_ok = _plan_c_live['rejoin_not_worse']
                _recalc_crossings = None
                if isinstance(_fuel_strategy_live, dict):
                    _recalc_crossings = _fuel_strategy_live.get(
                        'estimated_crossings_to_finish')
                    if not isinstance(_recalc_crossings, int):
                        _recalc_crossings = _fuel_strategy_live.get(
                            'provisional_laps_to_time_expiry')
                # B314：再計算もいまの通過回数を使い、量の予備は停止要否と同じ根拠（中心＋上側）にする。
                _recalc_central, _recalc_upper = repeat_stop_crossings(
                    is_time_race=_is_time_race, lap_crossings=(_milestone_laps, _lap_finish_upper),
                    fuel_strategy=_fuel_strategy_live, timed_evaluation=_timed_final_eval,
                    current_lap=lap)
                if _recalc_central is not None:
                    _recalc_crossings = _recalc_central
                _recalc_reserve = fuel_strategy_mod.stop_reserve_l(
                    (_fuel_strategy_live or {}).get('avg_fuel_per_lap'), _recalc_central, _recalc_upper)
                _recalc_inputs = {
                    'session_num': cur_snum,
                    'current_lap': int(lap) if isinstance(lap, (int, float)) else None,
                    'session_time_s': reader.read_double('SessionTime'),
                    'fuel_level_l': fuel,
                    'recent_fuel_per_lap_l': session_race_state_mod.recent_median(
                        clean_fuel_per_lap_hist),
                    'recent_pace_s': session_race_state_mod.recent_median(
                        clean_lap_time_hist),
                    'clean_laps_sampled': len(clean_fuel_per_lap_hist),
                    # `_option_crossings` はブリーフィング側の入れ子 if の中でしか
                    # 定義されないため、ここでは同じ権威（_fuel_strategy_live）から
                    # 独立に取り直す。未定義の変数に依存させない。
                    'crossings_to_finish': _recalc_crossings,
                    'reserve_l': (_fuel_strategy_live.get('reserve_l', 0.5)
                                  if isinstance(_fuel_strategy_live, dict) else 0.5),
                    'amount_reserve_l': _recalc_reserve,
                    'lap_dist_pct': reader.read_float('LapDistPct'),
                    'effective_capacity_l': session_effective_fuel_capacity_l,
                    'pit_now_forecast': _pit_now_forecast,
                    'pit_next_lap_forecast': _pit_next_forecast,
                    'position_forecasts':_position_forecasts,'comparison_source':_comparison_source,
                    # ★Plan C の成立条件は実測から埋める。示せないものは None のまま
                    #   ＝未証明。未証明は「満たされている」とは決して扱わない。
                    'rival_pitted_first': _recalc_rival_pitted,
                    'clean_air': _recalc_clean_air,
                    'rejoin_not_worse': _recalc_rejoin_ok,
                    # 燃費節約が「実際に起きている」証拠。目標値は提案時にラッチされる
                    # ので、その後の実測中央値がそれを下回れば達成＝独立した証拠になる。
                    'fuel_save_recent_l_per_lap': session_race_state_mod.recent_median(
                        clean_fuel_per_lap_hist),
                    # Plan B（アンダーカット）の成立条件：前走車への実測ペース優位。
                    # 正なら自車のクリーン中央値の方が速い。取れない時は None＝未証明。
                    'relative_pace_advantage_s': (
                        (_battle_context or {}).get('player_pace_advantage_s')),
                    'baseline_fuel_override': None,
                    'baseline_pace_override': None,
                }
                for _recalc_item in _pending_recalculations:
                    _item_inputs = dict(_recalc_inputs)
                    if _recalc_item.get('reason') == 'clean_3_laps_established':
                        # クリーン3周の確定だけは、その周に確定した基準値を書き込む。
                        _item_inputs['baseline_fuel_override'] = _pending_recalc_baselines.get('fuel')
                        _item_inputs['baseline_pace_override'] = _pending_recalc_baselines.get('pace')
                    _session_race_state, _recalc_verdict = execute_recalculation(
                        _session_race_state, _recalc_item, inputs=_item_inputs,
                        srs_mod=session_race_state_mod,
                        options_mod=strategy_options_mod)
                    if _recalc_verdict.get('available') and isinstance(_recalc_verdict.get('options'), dict):
                        _recommendation_sources['strategy_options']={'source_frame_sequence':_source_frame_sequence,'session_time_s':_race_facts_snapshot['source_frame']['session_time_s']}
                        _options_projection_provenance={}
                    # ★2026-09-16 Codex MD#1差戻し→MD#2差戻し：desktop向け`strategy_options`
                    #   （telemetry payloadのフィールド、6409で一度だけラッチされる）が
                    #   Bridge内部の再計算（`_session_race_state['active_plan_snapshot']`）と
                    #   同期していなかった問題と、同期させただけでは
                    #   `strategy_options_decision_sent`/`strategy_options_box_call_sent`
                    #   （Driverへ提示・合意・採点対象になった「active decision」を基準にした
                    #   フラグ）が古いPlanのまま残り、誤ったbox call・旧Planへの誤採点を
                    #   起こし得る問題——の両方を、本番関数`sync_desktop_strategy_options()`
                    #   （このpoll loopとテストが同じ関数を呼ぶ。詳細は同関数のdocstring）へ
                    #   集約した。
                    _pending_before_sync = pending_strategy_proposal
                    (strategy_options, strategy_options_decision_sent,
                     strategy_options_box_call_sent, pending_strategy_proposal,
                     strategy_options_proposal_sent) = sync_desktop_strategy_options(
                        verdict=_recalc_verdict, strategy_options=strategy_options,
                        active_decision_plan=active_decision_plan,
                        strategy_options_decision_sent=strategy_options_decision_sent,
                        strategy_options_box_call_sent=strategy_options_box_call_sent,
                        pending_strategy_proposal=pending_strategy_proposal,
                        strategy_options_proposal_sent=strategy_options_proposal_sent)
                    # ★WO-005 §4.4：`sync_desktop_strategy_options()`が再計算による
                    #   actionable signature相違でlocal `pending_strategy_proposal`を
                    #   Noneへ無効化した時、対応するLifecycle awaiting recordも
                    #   `proposal_superseded_by_recalculation`でterminal化する
                    #   （local変数だけ消してLifecycle側は放置しない）。
                    if (isinstance(_pending_before_sync, dict) and pending_strategy_proposal is None
                            and _race_strategy_state is not None):
                        _superseded_by_recalc_id = _pending_before_sync.get('decision_id')
                        if (isinstance(_superseded_by_recalc_id, str)
                                and _superseded_by_recalc_id in _race_strategy_state.plan_records):
                            _race_strategy_state, _supersede_recalc_outcome = (
                                plan_lifecycle_mod.cancel_plan(
                                    _race_strategy_state, decision_id=_superseded_by_recalc_id,
                                    reason='proposal_superseded_by_recalculation'))
                            log('PLAN LIFECYCLE PROPOSAL SUPERSEDED: '
                                'reason=proposal_superseded_by_recalculation decision_id=%s '
                                'status=%s'
                                % (_superseded_by_recalc_id, _supersede_recalc_outcome.status))
                    log(session_race_state_mod.format_recalculation_trace(
                        _session_race_state['last_recalculation']).replace('\n', ' | '))
                    log('STRATEGY RECALCULATION OUTCOME reason=%s available=%s '
                        'previous_plan=%s selected_plan=%s plan_changed=%s decision=%s '
                        'plan_c=%s'
                        % (_recalc_item.get('reason'), _recalc_verdict.get('available'),
                           _recalc_verdict.get('previous_plan'),
                           _recalc_verdict.get('selected_plan'),
                           _recalc_verdict.get('plan_changed'),
                           _recalc_verdict.get('reason'),
                           json.dumps(_recalc_verdict.get('plan_c_evidence') or {},
                                      ensure_ascii=False, separators=(',', ':'))))
                    _recalc_payload = _recalc_item.get('broadcast_payload')
                    if isinstance(_recalc_payload, dict):
                        _publish_or_stage({
                            **_recalc_payload,
                            'selected_plan': _recalc_verdict.get('selected_plan'),
                            'previous_plan': _recalc_verdict.get('previous_plan'),
                            'plan_changed': bool(_recalc_verdict.get('plan_changed')),
                            'message': _session_race_state['last_recalculation'][
                                'driver_message'],
                        })
                _pending_recalculations = []

            # A selected Plan B/C creates a second, mandatory trigger at its target lap.
            # 現行契約では確定したPlan A/B/Cのすべてを対象周の短いbox callへ接続する。
            # 事前決定済みPlanは対象周に一度だけ短いbox callを出す。
            # ★2026-09-16 Codex MD#3差戻し：ここは元々('A','B')限定で、Cが正しく決定
            #   されるようになっても(上のdecision-lock修正)、Cには一生box callが
            #   出ない欠陥が別にあった（decide_at_plan_aへのC上書きに隠れて未発見だった）。
            #   Cのtarget_lapもA/Bと同じ意味（その周にボックス）なので同じ経路で良い。
            # ★2026-09-16 Codex MD#4差戻し（P1-3）：以前はここで最新の`strategy_options`
            #   （常に変わり続ける計算推薦）を読んでいた。同じPlan文字（例えばB）のままでも
            #   再計算のたびにtarget_lap/set_fuel_lが変わり得るため、合意した内容と
            #   box callで指示する内容がずれ得た。合意済みで凍結された`active_decision_plan`
            #   だけを読む——`strategy_options_decision_sent`は、A（即時確定）またはB/Cが
            #   実際にDriver合意を経た（`resolve_strategy_proposal`が'accepted'を返した）
            #   時だけTrueになる契約なので、このゲート自体が「合意済み」を保証する。
            # WO-008 BOX authority/delivery runs every poll before this cadence
            # block; no legacy lap>=target or DISPATCHED-owned sent flag.
            _pit_phase_state = derive_pit_phase(
                lifecycle_state, onPit, lap, pit_exit_lap)
            if (_pit_phase_state == 'racing' and isinstance(lap, (int, float))
                    and isinstance(pit_exit_lap, (int, float)) and lap > pit_exit_lap):
                pit_exit_lap = None
            # Owned strategy plan.  It persists between requests and receives a
            # new revision only when an authoritative input changes.
            _plan_action = 'hold'
            _plan_reason = 'insufficient_data'
            _plan_set_fuel = None
            _plan_margin = None
            if isinstance(_fuel_strategy_live, dict):
                _plan_set_fuel = _fuel_strategy_live.get('set_fuel_l')
                _plan_margin = _fuel_strategy_live.get('margin_l')
                _owned_endurance = _fuel_strategy_live.get('endurance_plan') or {}
                if _owned_endurance.get('multi_stop') is True:
                    if _owned_endurance.get('box_this_lap') is True:
                        _plan_action, _plan_reason = (
                            'box', 'current_stint_fuel_window')
                    else:
                        _plan_action, _plan_reason = (
                            'hold', 'endurance_stint_in_progress')
                elif (_fuel_strategy_live.get('pit_required') is True
                        or (isinstance(_fuel_strategy_live.get('add_fuel_l'), (int, float))
                            and _fuel_strategy_live.get('add_fuel_l') > 0)):
                    _plan_action, _plan_reason = 'box', 'fuel_shortfall'
                elif isinstance(_plan_margin, (int, float)) and _plan_margin >= 0:
                    _plan_action, _plan_reason = 'push', 'fuel_margin'
            if not race_lifecycle.pit_plan_allowed(lifecycle_state):
                _plan_action, _plan_reason, _plan_set_fuel = 'hold', 'race_finished', None
            elif _pit_phase_state == 'pit_lane':
                _plan_action, _plan_reason = 'hold', 'pit_lane'
            elif _pit_phase_state == 'out_lap' and not (
                    isinstance(_fuel_strategy_live, dict)
                    and _fuel_strategy_live.get('pit_required') is True):
                _plan_action, _plan_reason = 'hold', 'out_lap'
            if _plan_gate_reason:
                _plan_action, _plan_reason, _plan_set_fuel = 'hold', _plan_gate_reason, None
            if isinstance(strategy_options,dict):
                _current_comparison = decide_plan_at_target(strategy_options,current_lap=int(lap),
                    current_fuel_l=fuel,avg_fuel_per_lap_l=session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
                    pit_now_forecast=_pit_now_forecast,pit_next_lap_forecast=_pit_next_forecast,
                    relative_pace_advantage_s=(_battle_context or {}).get('player_pace_advantage_s'),
                    options_mod=strategy_options_mod,battle_context=_battle_context,car_on_pitroad_all=car_on_pitroad_all,
                    fuel_save_recent_l_per_lap=session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
                    position_forecasts=_position_forecasts,comparison_source=_comparison_source,advice_authority_inputs=_wo008_inputs,
                    fuel_state={'fuel_level_l':fuel,'avg_fuel_per_lap_l':session_race_state_mod.recent_median(clean_fuel_per_lap_hist),
                        'reserve_l':(_fuel_strategy_live or {}).get('reserve_l',0.5),'effective_capacity_l':session_effective_fuel_capacity_l,
                        'crossings_to_finish':(_fuel_strategy_live or {}).get('estimated_crossings_to_finish')
                            or (_fuel_strategy_live or {}).get('provisional_laps_to_time_expiry')})
                strategy_options['position_comparison'] = _current_comparison['position_comparison']
            _plan_physical = None
            _plan_cycle = None
            if isinstance(_pit_now_forecast, dict) and _pit_now_forecast.get('available'):
                _plan_physical = ((_pit_now_forecast.get('likely') or {}).get('position'))
                _plan_cycle = ((((_pit_now_forecast.get('pit_cycle') or {})
                                  .get('if_pack_stops') or {}).get('likely') or {})
                               .get('position'))
            _plan_signature = (
                cur_snum, _plan_action, _plan_reason, _plan_set_fuel)
            if _plan_signature != strategy_plan_signature:
                strategy_plan_revision += 1
                strategy_plan_signature = _plan_signature
                strategy_plan = {
                    'session_num': cur_snum,
                    'revision': strategy_plan_revision,
                    'action': _plan_action,
                    'reason': _plan_reason,
                    'set_fuel_l': _plan_set_fuel,
                    'margin_l': _plan_margin,
                    'physical_exit_position': _plan_physical,
                    'conditional_cycle_position': _plan_cycle,
                    'updated_at_session_s': reader.read_double('SessionTime'),
                }
                log('STRATEGY PLAN update: ' + json.dumps(
                    strategy_plan, ensure_ascii=False, separators=(',', ':')))
            elif isinstance(strategy_plan, dict):
                # Forecast position is volatile evidence, not a strategy
                # revision.  Refresh it without manufacturing revision churn.
                strategy_plan['physical_exit_position'] = _plan_physical
                strategy_plan['conditional_cycle_position'] = _plan_cycle
            # ★Build 265 Codex 差戻し 3-4：クリーン周判定に使う証拠を telemetry payload に。
            #   renderer の `Every clean lap` / `Every 2 laps` はこの証拠から判断する
            #   (radio 経由の broadcast にも同じ evidence を乗せている・二方向）。
            #   `lap_valid_clean` は「現在進行中の周がまだクリーンで残っているか」の
            #   live prediction。radio の `lap_valid_clean` は完了周の確定判定。
            _telemetry_incidents_this_lap = (
                max(0, incidents - _lap_start_incidents)
                if isinstance(incidents, int) and isinstance(_lap_start_incidents, int)
                else 0)
            _telemetry_lap_valid_clean = bool(
                _telemetry_incidents_this_lap == 0
                and not _lap_had_pit_road
                and not _lap_had_pit_road_prev
                and not _lap_had_off_track)
            # V1 driver coaching: collapse the 60 Hz controls locally.  Raw
            # samples never leave the Bridge; renderer receives one compact
            # clean-lap evidence object with explicit exclusion reasons.
            _style_flags = reader.read_int('SessionFlags') or 0
            _style_yellow = bool(_style_flags & 0xC000)
            _style_traffic = any(
                isinstance(g, (int, float)) and 0 <= g < 1.5
                for g in (nearest_ahead_gap, nearest_behind_gap))
            _style_tyres = [x for x in (lfTemp, rfTemp, lrTemp, rrTemp)
                            if isinstance(x, (int, float))]
            _driving_style = driving_style_aggregator.update(
                session_key=(cur_snum, session_track, session_car_model),
                lap=int(lap) if isinstance(lap, int) else -1,
                lap_dist_pct=reader.read_float('LapDistPct'),
                speed_mps=_speech_speed, brake=brake_val, throttle=throttle_val,
                steering_rad=steering_angle, valid_clean=_telemetry_lap_valid_clean,
                on_pit_road=onPit, yellow=_style_yellow, traffic=_style_traffic,
                fuel_l=fuel,
                tyre_temp_c=(sum(_style_tyres) / len(_style_tyres)
                             if _style_tyres else None),
                last_lap_time_s=lapTime)
            # ★WO-005 §3.1：Lifecycle activeが存在するframeでは、driver-facing
            #   pit timing authorityもその凍結options projectionだけを読む。
            _telemetry_active_record = (
                plan_lifecycle_mod.active_plan_view(_race_strategy_state)
                if _race_strategy_state is not None else None)
            _timing_authority_options = (
                plan_lifecycle_adapter.legacy_strategy_options_projection(
                    _telemetry_active_record)
                if _telemetry_active_record is not None else strategy_options)
            if isinstance(_fuel_strategy_live, dict):
                _telemetry_timing_authority = (
                    plan_fuel_authority_mod.build_timing_authority(
                        _fuel_strategy_live, _timing_authority_options,
                        current_lap=lap, fuel_level_l=fuel,
                        endurance_plan=(_fuel_strategy_live.get('endurance_plan')
                                        or latest_endurance_plan)))
            _publish_or_stage({
                'type': 'telemetry_live',
                # 320 P-2：自車の周回内の位置。ピット退出から実際に1周走ったかを画面側が測る（周回番号では測れない）。
                'lap_dist_pct': reader.read_float('LapDistPct'),
                'class_pos': class_pos,
                'pos': pos,
                'fuel': round(fuel, 1) if fuel is not None else None,
                'best': round(personal_best, 3) if personal_best else None,
                'last': round(lapTime, 3) if (lapTime and lapTime > 0) else None,
                'lap': lap,
                # ★Codex P1-2（2026-09-07 差戻し）：この生の `lapsTot` は
                #   `classify_race_clock()` の検証（0<total<3000・現在周より先・
                #   is_race_session）を通していなかった。時間制レースでも iRacing の
                #   SessionLapsTotal は未使用センチネル（例：32767）を返すことがあり、
                #   それがそのまま desktop へ「総周回」として届いていた。desktop 側の
                #   `resolvePitLapCeiling()` はこれを最優先の authority として使うため、
                #   `finish_crossings_authority` が正しくても上書きされ、範囲外の周を
                #   誤って成立させ得た。**検証済みの `_laps_total_ok` の時だけ公開する**。
                'laps_total': lapsTot if (_laps_total_ok and lapsTot and lapsTot > 0) else None,
                'lap_valid_clean': _telemetry_lap_valid_clean,
                'incidents_this_lap': _telemetry_incidents_this_lap,
                'pit_in_this_lap': bool(_lap_had_pit_road),
                'pit_out_this_lap': bool(_lap_had_pit_road_prev),
                'off_track_this_lap': bool(_lap_had_off_track),
                'clean_lap_candidate_count': _clean_lap_candidate_count,
                'driving_style': _driving_style,
                # Never expose SessionLapsRemain for timed races: AI sessions
                # have supplied sentinel/stale values that became fabricated
                # 18/19-lap answers.  The clock model is the sole authority.
                'session_time_remaining_s': (
                    round(timeRemain, 1)
                    if (_is_time_race and isinstance(timeRemain, (int, float))
                        and 0 <= timeRemain < 100000)
                    else None),
                'race_plan': {
                    'kind': _race_plan['kind'],
                    'configured_duration_s': _configured_duration_s,
                    'session_state': cur_ss,
                    'racing_started': cur_ss == 4,
                },
                # SessionNum changes before the next SessionInfo refresh.  Use
                # the already parsed Sessions map so formation is Race now,
                # not the preceding Practice session for up to ten seconds.
                'session_type': cur_sess_type or info.get('current_session_type'),
                'session_num': cur_snum,
                # WO-006 command authority envelope.  source_frame_sequence is
                # the current telemetry frame, not the active Plan activation
                # frame; Desktop must send both back for fail-closed matching.
                'race_instance_id': _race_facts_snapshot.get('race_instance_id'),
                'source_frame_sequence': (
                    (_race_facts_snapshot.get('source_frame') or {}).get('sequence')),
                'driver_pit_sequence': _race_facts_snapshot.get('driver_pit_sequence'),
                'driver_pace_median_s': round(_driver_pace_median, 3)
                if _driver_pace_median is not None else None,
                'driver_pace_sample_count': len(_driver_pace_samples),
                'finish_crossings_authority': (
                    None if _milestone_laps is None else _milestone_laps if not _is_time_race
                    else max(1, _milestone_laps - max(0, int(lap) - _timed_final_eval['evaluated_lap']))
                    if isinstance(_timed_final_eval.get('evaluated_lap'), int)
                    and isinstance(lap, (int, float)) else _milestone_laps),
                'finish_crossings_status': (
                    'valid' if _milestone_laps is not None
                    else str(_timed_final_eval.get('reason') or 'unavailable')
                    if _is_time_race else
                    ('valid' if _legacy_laps_remaining is not None else 'unavailable')),
                # Plan-aware fuel questions (for example "another splash?")
                # need the checker clock itself, not only a no-stop crossing
                # count.  The desktop combines this with measured pit loss to
                # project how many complete laps remain after the stop.
                'timed_finish_forecast': ({
                    'confidence': _timed_final_eval.get('confidence'),
                    'reason': _timed_final_eval.get('reason'),
                    'leader_time_to_checkered_s': _timed_final_eval.get(
                        'leader_time_to_checkered_s'),
                    # ★B314：境界で1周増える可能性を含む上側の通過回数（燃料判定の安全側）。
                    'crossings_upper': _timed_final_eval.get('crossings_upper'),
                    'driver_time_to_next_sf_s': _timed_final_eval.get(
                        'driver_time_to_next_sf_s'),
                    'driver_avg_lap_s': round(_driver_avg_lap, 3)
                    if isinstance(_driver_avg_lap, (int, float)) else None,
                } if _is_time_race and isinstance(_timed_final_eval, dict)
                    else None),
                'post_stop_fuel_projection': _post_stop_fuel_projection,
                'gap_ahead': round(nearest_ahead_gap, 2) if nearest_ahead_gap is not None else None,
                # ★G2：queue に残った候補と突き合わせるための現在値。
                #   完成文だけを保持した候補は、これと照合して破棄・再構築する。
                'gap_authority': {
                    _d: ({'generation': _r.get('generation'),
                          'target_car_idx': _r.get('target_car_idx'),
                          'direction': _r.get('direction'),
                          'source_kind': _r.get('source_kind'),
                          'session_key': _r.get('session_key'),
                          'gap_s': _r.get('gap_s'),
                          'target_class': _r.get('target_class'),
                          'target_class_position': _r.get('target_class_position'),
                          'sampled_at': _r.get('sampled_at')}
                         if isinstance(_r, dict) and _r.get('speakable') else None)
                    for _d, _r in (gap_authority_records or {}).items()},
                'gap_behind': round(nearest_behind_gap, 2) if nearest_behind_gap is not None else None,
                'on_track': onTrack,
                'on_pit_road': bool(onPit),
                'lifecycle_state': lifecycle_state,
                'pit_phase_state': _pit_phase_state,
                'player_track_surface': player_track_surface,
                'incidents': incidents if type(incidents) is int else None,
                'pit_service_status': pit_service_status,
                'fuel_strategy': (dict(_fuel_strategy_live,pit_timing_authority=dict(_telemetry_timing_authority,calculation_source={'source_frame_sequence':_source_frame_sequence,'session_time_s':_race_facts_snapshot['source_frame']['session_time_s']},fuel_calculation_source=_recommendation_sources.get('fuel_strategy'))) if isinstance(_fuel_strategy_live,dict) else None),
                'endurance_fuel_plan': (
                    (_fuel_strategy_live or {}).get('endurance_plan')
                    if isinstance(_fuel_strategy_live, dict) else None),
                'strategy_plan': strategy_plan,
                'strategy_options': strategy_options,
                # ★WO-005 P1-11：Rendererが`fuel_strategy_warning`の
                #   `safety_override`をこのframeのcanonical active decisionと
                #   照合するための参照値（前フレームのlastTelemetryとの比較前提、
                #   既存`pit_timing_authority`二段guardと同じ設計）。
                'active_plan_decision_id': (
                    _telemetry_active_record.decision_id
                    if _telemetry_active_record is not None else None),
                'active_plan_revision': (
                    _telemetry_active_record.revision
                    if _telemetry_active_record is not None else None),
                # ★WO-005 REVISE 1 R3：safety_overrideの
                #   `activated_source_frame_sequence`と同じ安定値（activateされた
                #   frameで固定、毎frameは進まない）。decision_id/revisionだけでなく
                #   frameも一意照合できるようにする。
                'active_plan_activated_source_frame_sequence': (
                    _telemetry_active_record.activated_source_frame_sequence
                    if _telemetry_active_record is not None else None),
                'tires': tires,
                'tire_measurement': {
                    'available': _tire_measurement_available,
                    'source': 'pit_return' if _tire_measurement_available else 'unavailable_while_running',
                    'session_time_s': round(_tire_measurement_session_time, 1)
                    if isinstance(_tire_measurement_session_time, (int, float))
                    else None,
                },
                'damage_s': damage_s,
                'driving_controls': {
                    # Raw live values are evidence-only.  Coach logic must
                    # aggregate clean laps/corners before drawing conclusions.
                    'speed_mps': round(_speech_speed, 2)
                    if isinstance(_speech_speed, (int, float)) else None,
                    'steering_angle_rad': round(steering_angle, 4)
                    if isinstance(steering_angle, (int, float)) else None,
                    'brake': round(brake_val, 4)
                    if isinstance(brake_val, (int, float)) else None,
                    'throttle': round(throttle_val, 4)
                    if isinstance(throttle_val, (int, float)) else None,
                },
                'weather': weather,
                'standings_gaps': standings_gaps,
                'competitors': competitor_status,
                'pace_anchor': ({
                    'sequence': _source_frame_sequence,
                    'sampled_at': _tnow,
                    'session_time_s': _race_facts_snapshot['source_frame']['session_time_s'],
                    'own_completed_lap': _car_idx_lap_completed,
                    'cars': {idx: {'carNumber': car['carNumber'], 'rows': car['rows'], 'widening': car['widening']}
                             for idx, car in _pace_anchor_state['cars'].items() if car['rows']},
                } if _pace_anchor_state and _race_facts_snapshot else None),
                'battle_context': _battle_context,
                'pit_exit_forecast': _pit_now_forecast,
                'pit_next_lap_forecast': _pit_next_forecast,
                'pit_loss_calibration': _pit_now_calibration,
                # 320 P-3：上の要約がどの旗の条件の記録か（green／caution）。「実測が無い」を条件抜きで言わないため。
                'pit_loss_caution_state': _pit_now_caution,
                # 316：Driverの訂正と比較結果を、同じコース・車の記録へ返すためのキー。
                'pit_loss_scope': {'track': session_track, 'car_model': session_car_model},
                'faster_behind': _faster_behind,
                'pit_cycle_status': pit_cycle_tracker.status(),
                'pit_cycle_outcome': last_pit_cycle_outcome,
                'last_pit_service': last_pit_service,
                'leaders': {
                    'overall': ({
                        'car_idx': overall_leader_idx,
                        'name': car_name_map.get(overall_leader_idx),
                        'car_number': car_number_map.get(overall_leader_idx),
                        'class_name': car_class_name_map.get(overall_leader_idx),
                        'overall_pos': 1,
                        'gap_s': overall_leader_gap_s,
                        'lap': (car_laps_all[overall_leader_idx]
                                if car_laps_all and overall_leader_idx < len(car_laps_all)
                                and isinstance(car_laps_all[overall_leader_idx], int)
                                and car_laps_all[overall_leader_idx] > 0 else None),
                    } if overall_leader_idx is not None else None),
                    'player_class': next(({
                        'car_idx': c.get('car_idx'), 'name': c.get('name'),
                        'car_number': c.get('car_number'),
                        'class_pos': c.get('class_pos'), 'gap_s': c.get('gap_s'),
                        'lap': c.get('lap'),
                    } for c in competitor_status if c.get('class_pos') == 1),
                    ({'car_idx': player_car_idx,
                      'name': car_name_map.get(player_car_idx),
                      'car_number': car_number_map.get(player_car_idx),
                      'class_pos': 1, 'gap_s': 0.0,
                      'lap': (car_laps_all[player_car_idx]
                              if car_laps_all and player_car_idx < len(car_laps_all)
                              and isinstance(car_laps_all[player_car_idx], int)
                              and car_laps_all[player_car_idx] > 0 else None)}
                     if class_pos == 1 else None)),
                },
                # ★P0-3修正：現在セッション CustID を telemetry_live で送出（renderer が初期化時など summary 受信不可時に取得可能）
                #   共用生成関数（build_telemetry_identity_field）を使用。文字列grepではなく実処理で検証可能。
                'cust_id': build_telemetry_identity_field(info),
            })
            last_telem_ts = _tnow

        _box_active = plan_lifecycle_mod.active_plan_view(_race_strategy_state)
        _wo008_inputs=fuel_reference_mod.inputs_for_record(_box_active,_wo008_inputs,_fuel_reference_current,canonical_mod.PROCESS_EPOCH)
        _box_delivery_ledger,_box_authority_snapshot,_box_candidate = box_authority_delivery_mod.advance(
            _box_delivery_ledger,_box_active,_wo008_inputs,execution_gate=_plan_gate_reason,on_track=bool(onTrack))
        _canonical_last_facts=copy.deepcopy(_race_facts_snapshot)
        _canonical_last_inputs=copy.deepcopy(_wo008_inputs)
        _recommendations={'fuel_strategy':{'value':_fuel_strategy_live if '_fuel_strategy_live' in locals() else None,
             'calculation_source':_recommendation_sources.get('fuel_strategy'), 'role':'recommendation_not_execution'},
             'strategy_options':{'value':strategy_options,'calculation_source':_recommendation_sources.get('strategy_options'),**_options_projection_provenance,
             'role':'recommendation_not_execution'},
             'timed_finish_forecast':{'value':_timed_final_eval,'role':'prediction_not_wo008_execution','calculation_source':{'session_time_s':(_timed_final_eval or {}).get('evaluated_session_time_s'),'source_frame_sequence':None}}}
        _canonical_snapshot=canonical_mod.build(state=_race_strategy_state,facts=_race_facts_snapshot,
            inputs=_wo008_inputs,pit_store=_driver_pit_event_store,box_ledger=_box_delivery_ledger,
            box_projection=_box_authority_snapshot,gate_reason=_plan_gate_reason,
            telemetry_available=True,on_pit_road=onPit,on_track=onTrack,
            recommendations=_recommendations,last_driver_action=_last_driver_action,
            scope_closed=_plan_closed_identity==_plan_identity,collision=bool(_plan_collision_scope and _plan_collision_scope[:2]==_plan_identity),visit_open=_pit_visit_entry_fact is not None,continuity=_recovery_continuity(),origins=_recovery_origins)
        if _box_candidate is not None:
            _box_candidate.update(canonical_mod.refs(_canonical_snapshot))
            _box_delivery_ledger=box_authority_delivery_mod.bind_dispatch_ref(_box_delivery_ledger,_box_candidate['box_attempt']['attempt_id'],canonical_mod.refs(_canonical_snapshot))
        _boundary={'source_frame_sequence':_source_frame_sequence,'session_time_s':_race_facts_snapshot['source_frame']['session_time_s'],
            'on_pit_road':onPit if isinstance(onPit,bool) else (True if prev['onPit'] is True else None),'on_track':onTrack,'gap_unknown':_recovery_gap}
        if prev['onPit'] is True and onPit is False and onTrack is not True:_boundary['on_pit_road']=True
        _domains=_recovery_domains(_boundary)
        _material=recovery_mod.pack(_domains);_material['boundary'].pop('source_frame_sequence');_material['boundary'].pop('session_time_s')
        _fingerprint=recovery_mod.canonical(_material)
        _critical=any(e.get('type') in ('driver_plan_command_ack','box_delivery_ack','historical_settlement_ack','strategy_decision_ack','strategy_delivery_ack','fuel_reference_ack') for e in _canonical_staged) or _box_candidate is not None
        _boundary_known=recovery_mod.finite(_boundary['session_time_s']) and _boundary['session_time_s']>=0
        _should_commit=_critical or _fingerprint!=_recovery_fingerprint or _recovery_last_save_time is None or (_boundary_known and _boundary['session_time_s']-_recovery_last_save_time>=1.0)
        if _recovery_scope is not None and not _recovery_error and _should_commit and _boundary_known:
            try:
                _recovery_checkpoint_id=_recovery_store.commit(_recovery_scope,canonical_mod.PROCESS_EPOCH,_domains)
                _recovery_last_save_time=_boundary['session_time_s'];_recovery_fingerprint=_fingerprint;_recovery_committed=True
            except recovery_mod.RecoveryError as _write_error:
                _recovery_error=str(_write_error);_recovery_status='restore_failed';_recovery_committed=False;_box_candidate=None
                log('RECOVERY COMMIT FAILURE: '+_recovery_error)
        elif _recovery_scope is None or _recovery_error or not _boundary_known:_recovery_committed=False
        _wire_data=_canonical_snapshot.serialize();_wire_data['continuity']=_recovery_continuity()
        if not _recovery_committed:
            _wire_data['execution'].update(allowed=False,gate_reason=_recovery_error or 'identity_unsupported')
            _wire_data['box_delivery'].update(allowed_attempt_id=None,allowed_proof_id=None,valid_until_session_s=None)
            _wire_data['diagnostics'].append('uncommitted_readonly_state')
        _canonical_snapshot=canonical_mod.LifecycleSnapshot(_wire_data)
        _canonical_wire=_canonical_snapshot.serialize()
        broadcast(_canonical_wire)
        _remember_canonical_publication(_canonical_wire)
        # WO020 observation only: canonical identity transitions (change-only, bounded).
        BRIDGE_TRACE.lifecycle(_canonical_wire)
        if _canonical_telemetry is not None:
            broadcast(canonical_mod.project_telemetry(_canonical_snapshot,_canonical_telemetry))
        for _staged_event in _canonical_staged:
            _event_type=_staged_event.get('type');_trigger=_staged_event.get('trigger')
            if _event_type in ('driver_plan_command_ack','box_delivery_ack','historical_settlement_ack','strategy_decision_ack','strategy_delivery_ack','fuel_reference_ack') and not _recovery_committed:
                log('RECOVERY ACK HELD: uncommitted');BRIDGE_TRACE.dispatch(_staged_event,'HELD_UNCOMMITTED',_canonical_wire);continue
            _origin=_staged_event.get('origin_record_ref')
            _current_ids={r.decision_id:r for r in _race_strategy_state.plan_records.values()
                          if r.phase in ('active','awaiting_driver')} if _race_strategy_state else {}
            _origin_valid=(not _origin or _origin.get('decision_id') in _current_ids
                and _current_ids[_origin['decision_id']].revision==_origin['revision'])
            if _event_type=='radio' and _trigger in ('initial_strategy_plans','strategy_plan_decision','strategy_plan_proposal') and (not _origin_valid or _plan_gate_reason or not _recovery_committed):
                _actual_dispatch=BROADCAST_DROPPED
            else:
                if _event_type=='radio' and _trigger in ('fuel_warning','fuel_strategy_warning'):
                    _staged_event.update(fact_only=True,set_fuel_l=None,
                        safety_override=_staged_event.get('safety_override') if _origin_valid else None,pit_required=False,
                        execution_hold=_canonical_wire['execution']['gate_reason'] or 'dedicated_box_authority_only',
                        message='Fuel '+str(_staged_event.get('fuel'))+'. Execution held.')
                    # R-B314-15：許可容量が未取得の時はBOXの指示が別に出ない。不足とピットインの推定タイミングは伝える（量・設定値は出さない）。
                    if _staged_event.get('reference_pit_lap') is not None:
                        _staged_event['message']=('Fuel '+str(_staged_event.get('fuel'))+'. Short to the finish, '
                            +('pit stop needed. Estimated pit timing: no later than the end of lap %d. '%_staged_event['reference_pit_lap']
                              if _staged_event.get('reference_pit_reachable') else
                              'pit this lap. Fuel may not last to the pit, save fuel. ')
                            +'Session fuel limit unknown, no set amount.')
                # Historical ACKs echo original command/report refs. Radios carry
                # the final publication ref plus the untouched generation record.
                if _event_type not in ('driver_plan_command_ack','box_delivery_ack','historical_settlement_ack','fuel_reference_ack'):
                    _staged_event.update(canonical_mod.refs(_canonical_snapshot))
                _actual_dispatch=broadcast(_staged_event)
            if _trigger=='initial_strategy_plans':strategy_options_dispatch=_actual_dispatch
            elif _trigger=='strategy_plan_decision':
                strategy_options_decision_sent=_actual_dispatch==BROADCAST_DISPATCHED
            elif _trigger=='strategy_plan_proposal' and pending_strategy_proposal and _staged_event.get('dispatch_id')==pending_strategy_proposal.get('dispatch_id'):
                strategy_options_proposal_sent=_actual_dispatch==BROADCAST_DISPATCHED
                strategy_proposal_delivery_state='inflight' if strategy_options_proposal_sent else None
                if (not strategy_options_proposal_sent
                        and (pending_strategy_proposal.get('provisional_history') or {}).get('contract')==fuel_reference_mod.CONTRACT):
                    # No socket delivery occurred. Leave the native candidate
                    # awaiting and arm a bounded fresh transport attempt.
                    pending_strategy_proposal=None
            elif _trigger=='fuel_strategy_warning' and _actual_dispatch==BROADCAST_DISPATCHED:
                fuel_warning_band=_staged_event.get('fuel_band')
                fuel_strategy_warned=fuel_warning_band in (fuel_strategy_mod.TIGHT,fuel_strategy_mod.CRITICAL)
            elif _trigger=='fuel_strategy_safe' and _actual_dispatch==BROADCAST_DISPATCHED:
                fuel_warning_band=fuel_strategy_mod.SAFE;fuel_strategy_warned=False
            elif _trigger=='fuel_margin_hold':fuel_margin_hold_announced=_actual_dispatch==BROADCAST_DISPATCHED
            log('CANONICAL EVENT DISPATCH: type=%s trigger=%s result=%s snapshot=%s'%(_event_type,_trigger,_actual_dispatch,_canonical_wire['snapshot_id']))
            BRIDGE_TRACE.dispatch(_staged_event,_actual_dispatch,_canonical_wire)
        _box_authority_snapshot=canonical_mod.project_box(_canonical_snapshot,_box_authority_snapshot)
        broadcast(_box_authority_snapshot)
        log('BOX AUTHORITY SNAPSHOT: '+json.dumps(_box_authority_snapshot,ensure_ascii=False))
        if _box_candidate is not None and _canonical_wire['box_delivery']['allowed_attempt_id']:
            _box_candidate.update(canonical_mod.refs(_canonical_snapshot))
            _box_delivery_ledger=box_authority_delivery_mod.bind_dispatch_ref(
                _box_delivery_ledger,_box_candidate['box_attempt']['attempt_id'],canonical_mod.refs(_canonical_snapshot))
            _box_dispatch_result = broadcast(_box_candidate)
            _box_delivery_ledger = box_authority_delivery_mod.mark_dispatch(
                _box_delivery_ledger,_box_candidate['box_attempt']['attempt_id'],_box_dispatch_result)
            BRIDGE_TRACE.dispatch(_box_candidate,_box_dispatch_result,_canonical_wire)
            try:
                _recovery_checkpoint_id=_recovery_store.commit(_recovery_scope,canonical_mod.PROCESS_EPOCH,_recovery_domains(_boundary))
            except recovery_mod.RecoveryError as _write_error:
                _recovery_error=str(_write_error);_recovery_committed=False;_recovery_status='restore_failed'
                log('RECOVERY POST DISPATCH FAILURE: '+_recovery_error)
            log('BOX ATTEMPT: '+json.dumps(_box_candidate,ensure_ascii=False))
        strategy_options_box_call_sent = box_authority_delivery_mod.audible_for(
            _box_delivery_ledger,active_decision_id)


        # Preserve a known open visit until BOTH exit facts are observed.
        # Unknown after known-False breaks the entry edge instead of forging
        # False->True through an unread frame. SDK-inactive loops do not
        # update this boundary cache at all. Raw canonical pit stays None.
        _pit_boundary_carry = onPit if isinstance(onPit,bool) else (True if prev['onPit'] is True else None)
        if prev['onPit'] is True and onPit is False and onTrack is not True:
            _pit_boundary_carry = True
        prev.update({'pos': pos, 'class_pos': class_pos, 'fuel': fuel, 'lap': lap,
                     'lapsTot': lapsTot, 'onPit': _pit_boundary_carry})
        time.sleep(0.1)  # 0.1秒ポーリング = コントロールライン通過を0.1秒以内に検知


# 保存済みのボタン割当を「今接続されているジョイスティック」から解決する。
#   index（接続順）だけで照合すると、機材を増やしたりUSB挿し直しで順番が変わった時に
#   別デバイスのボタンを静かに監視し続けてしまい、押しても何も起きない“無言の故障”になる
#   （2026-07-11の耐久レースで実際に発生：4時間PTTが一度も発火せず気づかれなかった）。
#   デバイス名が保存されていれば名前で優先照合し、順番が変わっても壊れないようにする。
#   旧形式（nameフィールドが無い設定ファイル）は今まで通りindexを信頼（後方互換）。
def _resolve_bound_joy(binding, sticks):
    if not binding:
        return None
    bname = binding.get("name")
    if bname:
        for idx, js in sticks.items():
            if js.get_name() == bname:
                return idx
        return None
    bjoy = binding.get("joy")
    return bjoy if bjoy in sticks else None


# ── ジョイスティック/ハンドル監視（PTT用・フルスクリーン裏でも動く）──
# pygameでボタンを直接読む。フォーカス不要＝iRacingがフルスクリーンでも検出できる。
def poll_joystick():
    global ptt_capturing, ptt_pressed, ptt_binding, vol_capturing, ptt_mismatch_warned
    try:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")  # 画面不要
        # フォーカスが無く（iRacingがフルスクリーン前面）てもジョイスティック入力を受け取る
        os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
        import pygame
        pygame.init()
        pygame.joystick.init()
    except Exception as e:
        log("PTT joystick disabled (pygame unavailable): " + str(e))
        return

    sticks = {}
    last_scan = 0
    log("PTT joystick monitor started")

    # ジョイスティック一覧をゼロから作り直す。
    # ★2026-07-19 まーぼー12h走行で発覚した根本対策：MOZA等のベースが長時間走行中に一瞬USB再列挙
    #   すると、pygameの古いJoystickハンドルは「全ボタン0を返すだけの死体」になる（エラーも出ない）。
    #   従来のスキャンは追加しかしないため死んだハンドルが残り続け、PTTも再設定モードも永久に無反応だった。
    #   quit()→init()でSDLのデバイス列挙ごと刷新し、ハンドルを全部作り直すのが唯一確実な蘇生手段。
    def _rebuild_sticks(reason):
        out = {}
        try:
            pygame.joystick.quit()
            pygame.joystick.init()
            for i in range(pygame.joystick.get_count()):
                try:
                    js = pygame.joystick.Joystick(i)
                    js.init()
                    out[i] = js
                    log("PTT: joystick %d connected: %s (%d buttons) [%s]" % (i, js.get_name(), js.get_numbuttons(), reason))
                except Exception:
                    pass
        except Exception as e:
            log("PTT: joystick rebuild failed (%s): %s" % (reason, e))
        # ★2026-07-19 まーぼー実機で発覚した無限ループの根絶：quit()→init() 自体が
        #   JOYDEVICEADDED を再生成する。それを次ループのgetが拾ってまた作り直し…と自己増殖し、
        #   ハンドルが毎フレーム破壊再生成されてPTTが誤動作(押しっぱなし・再登録不可)になっていた。
        #   自分が生んだデバイスイベントをここで破棄して連鎖を断つ。
        try:
            pygame.event.pump()
            pygame.event.clear([pygame.JOYDEVICEADDED, pygame.JOYDEVICEREMOVED])
        except Exception:
            pass
        return out

    REBUILD_DEBOUNCE = 3.0   # 再構築は最短3秒に1回まで（自己増殖ループの二重安全網）
    # 起動時に一度スキャン（接続済みデバイスを即バインド。イベント待ちにしない）
    sticks = _rebuild_sticks("startup")
    last_rebuild = time.time()
    while True:
        try:
            try:
                pygame.event.pump()
            except Exception:
                pass
            now = time.time()
            # デバイスの抜き差しイベントを検知したら一覧を全再構築（本命の蘇生経路）。
            # ★デバウンス必須：quit/initの自己生成イベント＋MOZA等が周期的に出すイベントで
            #   毎フレーム再構築される事故を防ぐ（get自体はイベントを消費するので溜まらない）。
            try:
                dev_events = pygame.event.get([pygame.JOYDEVICEADDED, pygame.JOYDEVICEREMOVED])
                if dev_events and now - last_rebuild > REBUILD_DEBOUNCE:
                    sticks = _rebuild_sticks("device change")
                    last_rebuild = time.time()
            except Exception:
                pass
            # 接続スキャン（2秒ごと）：本数の食い違い or 死んだハンドルを検知したら全再構築。
            # デバイスイベントを取り逃した場合の保険（イベント＋ポーリングの二重防御）。同じくデバウンス。
            if now - last_scan > 2:
                last_scan = now
                try:
                    cnt = pygame.joystick.get_count()
                except Exception:
                    cnt = 0
                dead = False
                for i, js in list(sticks.items()):
                    try:
                        js.get_numbuttons()   # 死んだハンドルはここで例外を吐く（吐かずに0を返す型はイベント側が拾う）
                    except Exception:
                        dead = True
                        break
                if (dead or cnt != len(sticks)) and now - last_rebuild > REBUILD_DEBOUNCE:
                    sticks = _rebuild_sticks("health check")
                    last_rebuild = time.time()

            # 各ジョイスティックのボタン読み取り
            for i, js in list(sticks.items()):
                try:
                    nb = js.get_numbuttons()
                except Exception:
                    continue
                for b in range(nb):
                    try:
                        pressed = js.get_button(b) == 1
                    except Exception:
                        continue
                    if not pressed:
                        continue
                    # 設定モード：押された最初のボタンを登録
                    if ptt_capturing:
                        ptt_binding = {"joy": i, "button": b, "name": js.get_name()}
                        save_ptt_config()
                        ptt_capturing = False
                        ptt_mismatch_warned = False
                        broadcast({'type': 'ptt_set', 'joy': i, 'button': b})
                        log("PTT bound: joystick %d button %d (%s)" % (i, b, js.get_name()))
                    # 音量ボタン設定モード（up/down）：押されたボタンをその方向に登録
                    elif vol_capturing in ("up", "down"):
                        vol_binding[vol_capturing] = {"joy": i, "button": b, "name": js.get_name()}
                        save_vol_config()
                        broadcast({'type': 'vol_set', 'dir': vol_capturing, 'joy': i, 'button': b})
                        log("VOL bound: %s -> joystick %d button %d (%s)" % (vol_capturing, i, b, js.get_name()))
                        vol_capturing = None

            # 登録済みボタンの押下/離しを監視 → PTTイベント送信（デバイス名優先で解決）
            resolved_joy = _resolve_bound_joy(ptt_binding, sticks)
            if ptt_binding:
                if resolved_joy is not None:
                    ptt_mismatch_warned = False
                elif ptt_binding.get("name") and not ptt_mismatch_warned:
                    # 登録した名前のデバイスが見つからない＝押しても永久に無反応になる状態。
                    # ここで黙らず必ず知らせる（無言の故障が一番怖い）。
                    broadcast({'type': 'ptt_mismatch', 'expected_name': ptt_binding.get("name")})
                    log("PTT: bound device not found (" + ptt_binding.get("name") + ") — rebind needed")
                    ptt_mismatch_warned = True
            if resolved_joy is not None:
                js = sticks[resolved_joy]
                try:
                    cur = js.get_button(ptt_binding["button"]) == 1
                except Exception:
                    cur = False
                if cur and not ptt_pressed:
                    ptt_pressed = True
                    # ★v3 Codex P0-1：PTT を activity 判定から完全削除。
                    #   非搭乗中も本人が観戦しつつ PTT で会話するのは正常操作のため、
                    #   PTT 押下を再搭乗信号にすると誤活性する。activity 変更は行わない。
                    # ★2026-07-27：renderer往復を待たず、この入力エッジで録音開始。
                    #   短い第一声がストリームopen前に欠けて STT empty になる窓を最小化する。
                    _ptt_physical_edge(True)
                elif not cur and ptt_pressed:
                    ptt_pressed = False
                    # 離したエッジでも即停止。rendererから戻る重複CMDは関数側で無害化する。
                    _ptt_physical_edge(False)

            # 音量ボタン監視：押した瞬間（立ち上がりエッジ）に1段変更を送る。
            # ダイヤル（ロータリー）は1クリック=1パルスなので、回すたびに1段動く。
            for d in ("up", "down"):
                bind = vol_binding.get(d)
                rj = _resolve_bound_joy(bind, sticks)
                if rj is not None:
                    js = sticks[rj]
                    try:
                        cur = js.get_button(bind["button"]) == 1
                    except Exception:
                        cur = False
                    if cur and not vol_pressed[d]:
                        vol_pressed[d] = True
                        broadcast({'type': 'volume', 'dir': d})
                    elif not cur and vol_pressed[d]:
                        vol_pressed[d] = False

            time.sleep(0.03)  # 約33Hzで監視（押下を即検知）
        except Exception:
            time.sleep(0.2)


async def handler(websocket):
    global ptt_capturing, ptt_lang, vol_capturing, selected_mic_index, ptt_test_active, usage_session_id, chief_engineer_config
    connected_clients.add(websocket)
    log("Browser connected (" + str(len(connected_clients)) + " client)")
    try:
        await websocket.send(json.dumps({'type': 'connected', 'schema_version': 1, 'bridge_process_epoch': canonical_mod.PROCESS_EPOCH}))
        if _last_committed_canonical is not None:
            await websocket.send(json.dumps(_last_committed_canonical))
        # Browser late join時の副作用なし状態同期。Activeならrendererを即座に緑へ、
        # memory open/status 0なら「Telemetry待ち」へする。iracing_connectedを再送すると
        # usage session再発行・briefing再実行を起こすため、専用snapshotを使う。
        await websocket.send(json.dumps({'type': 'iracing_status',
                                         'detected': bool(_iracing_mem_detected),
                                         'telemetry_active': bool(_iracing_telemetry_active)}))
        # 現在のPTT設定・音量ボタン設定を通知
        await websocket.send(json.dumps({'type': 'ptt_config', 'binding': ptt_binding}))
        await websocket.send(json.dumps({'type': 'vol_config', 'binding': vol_binding}))
        # renderer再接続時も、その瞬間の走行安全窓を必ず同期する。
        await websocket.send(json.dumps({'type': 'speak_gate',
                                         'window_ok': bool(_gate_window_ok),
                                         'active': bool(_gate_active)}))
        # マイク一覧＋現在の選択を通知（UIのマイク選択UI初期化用）
        await websocket.send(json.dumps({'type': 'mic_list', 'devices': list_input_devices(), 'selected': selected_mic_index}))
        # クライアントからのコマンド受信（PTT設定など）
        async for raw in websocket:
            try:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                cmd = msg.get('cmd')

                # log_line = rendererからの会話ログ転送。デバッグログに会話(AI返答含む)を残す。
                # スクショ無しで後から会話を追えるように(Yuji時短)。CMDノイズは出さない。
                if cmd == 'spoke':
                    # rendererが実際に再生を開始した通知。ここで予算を消費する（Codex指摘の修正）。
                    # ⚠️2026-07-20 このスコープの受信メッセージは msg。data と書いて NameError を投げ、
                    #   発話のたびに websocket ハンドラごと落ちて接続が切れていた（実走で発覚）。
                    director_commit(int(msg.get('prio', 4)), str(msg.get('kind', 'radio')))
                    continue
                if cmd == 'quiet_mode':
                    # ★2026-07-20 ドライバーの「あんまり喋らなくていい」を構造で受ける。
                    #   P3〜P5(戦略/情報/雑談)の予算を絞るだけで、P0/P1(安全)には一切効かない。
                    #   実走でモデルが「言わなくていいと言われたから速いクラスを報告しなかった」と述べた
                    #   事故の再発防止＝"静かに"の意味をプロンプトでなく仕組みで限定する。
                    set_quiet_mode(int(msg.get('seconds', 600)))
                    continue
                if cmd == 'log_line':
                    log("CONVO " + str(msg.get('text', '')))
                    continue
                if cmd == 'usage_session':
                    # コスト計測用session_id。64文字以内・認証やログ機微情報には使わない。
                    sid = msg.get('session_id')
                    if isinstance(sid, str) and 0 < len(sid) <= 64:
                        usage_session_id = sid
                        log("USAGE_SESSION " + sid)
                    continue
                if cmd == 'chief_engineer_config':
                    names = [str(x).strip()[:30] for x in (msg.get('roster') or []) if str(x).strip()][:3]
                    idx = msg.get('current_index', 0)
                    if not isinstance(idx, int) or idx < 0 or idx >= max(1, len(names)):
                        idx = 0
                    chief_engineer_config = {'enabled': msg.get('enabled') is True,
                                             'roster': names, 'current_index': idx}
                    log('CHIEF ENGINEER CONFIG enabled=%s roster=%s current=%s' %
                        (chief_engineer_config['enabled'], names, idx))
                    continue
                log("CMD received: " + str(cmd))
                if cmd == "ptt_start":
                    lang = msg.get('lang')
                    if lang:
                        ptt_lang = lang
                        log("PTT STT language -> " + str(lang))
                    # ★v3 Codex P0-1：PTT は activity 変更源にしない（観戦者会話でも押されるため）
                    # ★WO016：capture_id付きのrenderer CMDは物理テイクの確認のみ。新しいテイクを作らない。
                    _ptt_renderer_start(msg.get('capture_id'))
                elif cmd == "ptt_abort":
                    abort_ptt_record()
                elif cmd == "resume_driving_support":
                    # ★v3 Codex P0-1：明示的な運転支援再開 CMD。renderer UI から手動発火する。
                    #   通常 PTT と兼用不可・独立操作。HANDOFF/INACTIVE から ACTIVE 復帰の唯一の
                    #   確定シグナル。将来 UI ボタン追加まで renderer から直接送信可能。
                    _mark_manual_resume_signal()
                    log("MANUAL RESUME: driving support resume requested by user")
                elif cmd == 'driver_damage_report':
                    # ★Build 266 Phase E：確定STTテキストのうち renderer が損傷関連と
                    #   判定したものを転送する。分類自体は session_race_state.
                    #   parse_driver_reported_damage() が bridge 側で行う（単一の真実源）。
                    _text = msg.get('text')
                    if isinstance(_text, str) and _text.strip():
                        _queue_driver_damage_report(_text)
                        log('DRIVER DAMAGE REPORT queued: ' + _text.strip())
                elif cmd == 'historical_settlement':
                    _queue_historical_settlement(msg)
                elif cmd == 'box_delivery_report':
                    _queue_box_delivery_report(msg)
                elif cmd == 'driver_plan_command':
                    # WO-006: preserve the complete identity envelope.  Do not
                    # classify natural language or apply lifecycle state in the
                    # websocket thread.
                    _queue_driver_plan_command(msg)
                    log('DRIVER PLAN COMMAND queued: command_id=%s intent=%s'
                        % (msg.get('command_id'), msg.get('intent')))
                elif cmd == 'driver_plan_reason':
                    _reason = dict(msg)
                    _reason['_reason_only'] = True
                    _queue_driver_plan_command(_reason)
                    log('DRIVER PLAN REASON queued: command_id=%s'
                        % msg.get('command_id'))
                elif cmd == 'fuel_reference_request':
                    _queue_fuel_reference(msg)
                elif cmd in ('pit_sample_invalidate', 'pit_compare_outcome'):
                    _queue_pit_memory(msg)
                elif cmd == 'refuel_requirement':
                    if _set_driver_refuel_requirement(msg):
                        log('REFUEL REQUIREMENT: required=%s session_num=%s'
                            % (msg.get('refuels_required'), msg.get('session_num')))
                elif cmd == 'strategy_decision_response':
                    # ★2026-09-16 Codex MD#4差戻し（P1-2）：DesktopのLuna会話（提案→合意
                    #   状態機械）でDriverが戦略提案に応答した結果をBridgeへ送り返す。
                    #   Bridgeはこれを見るまでactive_decision_id/planへ昇格しない
                    #   （＝box call・pit outcome・summaryの正本にしない）。
                    _decision_id = msg.get('decision_id')
                    _accepted = msg.get('accepted')
                    _response_session_num = msg.get('session_num')
                    _queue_strategy_decision_response(
                        _decision_id, _accepted, session_num=_response_session_num,
                        dispatch_id=msg.get('dispatch_id'))
                    log('STRATEGY DECISION RESPONSE queued: decision_id=%s accepted=%s '
                        'session_num=%s' % (_decision_id, _accepted, _response_session_num))
                elif cmd == 'strategy_decision_delivery':
                    # ★2026-09-17 Codex MD#8差戻し（P1）：Desktopの配送結果
                    #   （audible／dropped_before_audible／audible_interrupted／
                    #   suppressed_by_user）。audibleを受けるまで「提示済み」を確定せず、
                    #   失敗ではpending/sentを解除して再提案できるようにする。
                    _queue_strategy_delivery_report(
                        msg.get('decision_id'), msg.get('outcome'),
                        session_num=msg.get('session_num'),
                        dispatch_id=msg.get('dispatch_id'),
                        utterance_id=msg.get('utterance_id'),
                        text_hash=msg.get('text_hash'))
                    log('STRATEGY DELIVERY queued: decision_id=%s outcome=%s session_num=%s'
                        % (msg.get('decision_id'), msg.get('outcome'), msg.get('session_num')))
                elif cmd == "ptt_stop":
                    # ★WO016：capture_id付きは、そのテイクが今も録音中の時だけ止める（別テイクを止めない）。
                    _ptt_renderer_stop(msg.get('capture_id'))
                elif cmd == 'ptt_setup':
                    ptt_capturing = True
                    log("PTT setup mode: waiting for button press")
                elif cmd == 'ptt_cancel':
                    ptt_capturing = False
                elif cmd == 'vol_setup':
                    which = msg.get('dir')
                    if which in ('up', 'down'):
                        vol_capturing = which
                        log("VOL setup mode (%s): waiting for button press" % which)
                elif cmd == 'vol_cancel':
                    vol_capturing = None
                elif cmd == 'mic_list':
                    # マイク一覧を再列挙して返す（USB抜き差し後の更新用）
                    await websocket.send(json.dumps({'type': 'mic_list',
                        'devices': list_input_devices(), 'selected': selected_mic_index}))
                elif cmd == 'mic_select':
                    idx = msg.get('index')
                    selected_mic_index = idx if isinstance(idx, int) and idx >= 0 else None
                    save_mic_config()
                    log("mic selected -> " + str(selected_mic_index))
                    await websocket.send(json.dumps({'type': 'mic_config', 'selected': selected_mic_index}))
                elif cmd == 'mic_test_start':
                    ptt_test_active = True
                    log("mic test start")
                elif cmd == 'mic_test_stop':
                    ptt_test_active = False
                    log("mic test stop")
            except Exception as _cmd_err:
                # ★2026-07-20 1コマンドの失敗で websocket ハンドラごと落とさない。
                #   実走で cmd="spoke" 内の NameError がハンドラを殺し、Lunaが喋るたびに接続が切れ、
                #   ドライバーの問いかけに一切応答できない状態になった（予選が丸ごと無駄になった）。
                log("CMD handler error (connection kept alive): %s -> %s" % (msg.get("cmd"), _cmd_err))
                continue
    finally:
        connected_clients.discard(websocket)

async def monitor_poll_thread(thread):
    """Fail loudly when the telemetry worker dies instead of leaving a green UI."""
    while thread.is_alive():
        await asyncio.sleep(2)
    log("FATAL TELEMETRY: poll_iracing thread stopped")
    broadcast({
        'type': 'telemetry_error',
        'code': 'poll_thread_stopped',
        'message': 'Telemetry processing stopped. Restart PITWALL.',
    })


async def main():
    global loop
    loop = asyncio.get_running_loop()
    # ⚠️以前は"w"(上書き)で起動毎にログを消していた→アプリ再起動(バグ対処等)すると
    # 直前セッションの記録が消え、後から原因診断できなくなる問題があった(2026/7/5判明)。
    # 追記＋セッション区切りマークに変更し、複数起動をまたいで履歴を残す。
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n=== OMORAY PITWALL Bridge session start (BUILD " + BUILD_VERSION + ") ===\n")
    except Exception:
        pass
    load_ptt_config()
    load_vol_config()
    load_mic_config()
    t = threading.Thread(target=poll_iracing, daemon=True)
    t.start()
    tj = threading.Thread(target=poll_joystick, daemon=True)
    tj.start()
    # マイクキャプチャスレッド起動（pyaudio）
    init_mic()
    tm = threading.Thread(target=record_ptt_audio, daemon=True)
    tm.start()
    print("OMORAY PITWALL Bridge  BUILD " + BUILD_VERSION + "  started")
    print("WebSocket: ws://localhost:" + str(PORT))
    log("Waiting for iRacing...")
    poll_watchdog = asyncio.create_task(monitor_poll_thread(t))
    async with websockets.serve(handler, "localhost", PORT):
        try:
            await asyncio.Future()
        finally:
            poll_watchdog.cancel()

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == '--practice-profile-json':
        sys.exit(practice_profile.main(['--json'] + sys.argv[2:]))
    asyncio.run(main())
