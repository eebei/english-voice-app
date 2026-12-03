"""315：音声からのピット設定（給油の追加量・タイヤ交換）。

流れ：Desktopで復唱 → Driverが明示承認 → ここで検査 → iRacingのbroadcastメッセージを送る →
テレメトリの PitSvFuel / PitSvFlags を読み戻して一致した時だけ「確認した」。
送信できたことは成功ではない。Windows／iRacing実機では未確認（Desktop側は既定で無効）。
"""
import sys

BROADCAST_PIT_COMMAND = 9       # irsdk_BroadcastPitCommand
CMD_FUEL = 2                    # var2 = 追加量(L)
CMD_LF, CMD_RF, CMD_LR, CMD_RR = 3, 4, 5, 6
CMD_CLEAR_TIRES = 7
CMD_CLEAR_FUEL = 11
TIRE_FLAGS = 0x01 | 0x02 | 0x04 | 0x08
FUEL_FLAG = 0x10
ACTIONS = ('set_fuel', 'clear_fuel', 'tyres_on', 'tyres_off')
REQUEST_TTL_S = 15.0
READBACK_TIMEOUT_S = 3.0
MAX_FUEL_L = 200


def messages_for(action, litres=None):
    if action == 'set_fuel':
        return [(CMD_FUEL, int(litres))]
    if action == 'clear_fuel':
        return [(CMD_CLEAR_FUEL, 0)]
    if action == 'tyres_on':
        return [(c, 0) for c in (CMD_LF, CMD_RF, CMD_LR, CMD_RR)]   # 0＝空気圧は現在の設定のまま
    if action == 'tyres_off':
        return [(CMD_CLEAR_TIRES, 0)]
    raise ValueError(action)


def readback_matches(action, litres, flags, fuel):
    if not isinstance(flags, int):
        return False
    if action == 'set_fuel':
        return bool(flags & FUEL_FLAG) and isinstance(fuel, (int, float)) and abs(fuel - litres) <= 0.6
    if action == 'clear_fuel':
        return not flags & FUEL_FLAG
    if action == 'tyres_on':
        return flags & TIRE_FLAGS == TIRE_FLAGS
    return flags & TIRE_FLAGS == 0


def windows_sender():
    """iRacingへbroadcastする関数。Windows以外では None（未対応）。"""
    if sys.platform != 'win32':
        return None
    import ctypes
    user32 = ctypes.windll.user32
    message_id = user32.RegisterWindowMessageW('IRSDK_BROADCASTMSG')
    if not message_id:
        return None

    def send(command, value):
        wparam = (BROADCAST_PIT_COMMAND & 0xFFFF) | ((command & 0xFFFF) << 16)
        return bool(user32.SendNotifyMessageW(0xFFFF, message_id, wparam, int(value)))
    return send


class PitCommandRunner:
    def __init__(self, sender):
        self.sender = sender
        self.queue = []
        self.active = None
        self.seen = set()

    def submit(self, msg, now):
        """websocketから受けた承認済みの依頼を積む（検査は step で現在のレースに対して行う）。"""
        self.queue.append((dict(msg) if isinstance(msg, dict) else {}, now))

    def _result(self, request, outcome, reason=None, flags=None, fuel=None):
        return {'type': 'pit_setting_result', 'command_id': request.get('command_id'), 'action': request.get('action'),
                'litres': request.get('litres'), 'outcome': outcome, 'reason': reason,
                'readback': {'flags': flags, 'fuel_l': round(fuel, 1) if isinstance(fuel, (int, float)) else None}}

    def _reject_reason(self, request, received, now, race_instance_id, session_num):
        if not request.get('command_id') or request.get('command_id') in self.seen:
            return 'duplicate_or_missing_id'
        if request.get('approved') is not True:
            return 'not_approved'
        if request.get('action') not in ACTIONS:
            return 'unknown_action'
        if request.get('action') == 'set_fuel':
            litres = request.get('litres')
            if not isinstance(litres, int) or isinstance(litres, bool) or not 1 <= litres <= MAX_FUEL_L:
                return 'fuel_out_of_range'
        if (not race_instance_id or request.get('race_instance_id') != race_instance_id
                or request.get('session_num') != session_num):
            return 'other_race_or_session'
        if now - received > REQUEST_TTL_S:
            return 'expired'
        return None

    def step(self, now, *, race_instance_id, session_num, flags, fuel):
        """poll 1回分。返すのは Desktop へ送る結果（0件以上）。"""
        results = []
        if self.active:
            request, sent_at = self.active
            if request.get('race_instance_id') != race_instance_id or request.get('session_num') != session_num:
                results.append(self._result(request, 'unconfirmed', 'race_changed'))
                self.active = None
            elif now > sent_at and readback_matches(request['action'], request.get('litres'), flags, fuel):
                results.append(self._result(request, 'confirmed', flags=flags, fuel=fuel))
                self.active = None
            elif now - sent_at >= READBACK_TIMEOUT_S:
                results.append(self._result(request, 'mismatch', 'readback_timeout', flags, fuel))
                self.active = None
        while self.queue and not self.active:
            request, received = self.queue.pop(0)
            reason = self._reject_reason(request, received, now, race_instance_id, session_num)
            if request.get('command_id'):
                self.seen.add(request['command_id'])
            if reason:
                results.append(self._result(request, 'rejected', reason))
                continue
            if self.sender is None:
                results.append(self._result(request, 'unsupported', 'no_iracing_broadcast'))
                continue
            try:
                sent = all([self.sender(c, v) for c, v in messages_for(request['action'], request.get('litres'))])
            except Exception as error:
                sent, reason = False, repr(error)[:80]
            if not sent:
                results.append(self._result(request, 'send_failed', reason))
                continue
            self.active = (request, now)
        return results
