from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Callable, List

from PyQt5.QtCore import QThread, Qt
from can import Message

from core.Util import print_warn, print_debug
from core.entity.SignalValue import SignalValue
from core.parser.BLFParser import BLFParser
from core.parser.MessageParser import MessageParser

BEIJING_TIMEZONE = timezone(timedelta(hours=8))


@dataclass
class AbstractResult:
    rel_timestamp: str
    timestamp: str
    channel: str
    direction: str
    signal_name: str


@dataclass
class ValueResult(AbstractResult):
    raw_display: str
    physical_display: str


@dataclass
class FrameResult(AbstractResult):
    raw_value: int
    physical_value: float
    cycle_time: float = 0.0  # 报文周期（毫秒），0 表示未知


StartCallback = Callable[[], None]
FinishCallback = Callable[[List[AbstractResult], bool], None]
ErrorCallback = Callable[[str], None]


class AnalyseHelper:
    def __init__(self):
        self.watching_map: {} = None

        self.thread: QThread = None
        self.blf_parser = None

        self.started: StartCallback = None
        self.finished: FinishCallback = None
        self.error: ErrorCallback = None

        self.analyse_results: List[AbstractResult] = list()
        self.last_values = {}  # 用于记录每个信号的上一个值

        self.each_frame = False

    def on_close_event(self):
        if self.thread and self.thread.isRunning():
            self.thread.quit()
            if not self.thread.wait(2000):
                self.thread.terminate()
                self.thread.wait()

    def register_callbacks(self, started: StartCallback = None, finished: FinishCallback = None,
                           error: ErrorCallback = None):
        self.started = started
        self.finished = finished
        self.error = error

    def prepare_analysing(self):
        # 1. 停止并等待旧线程结束
        if self.thread:
            # 断开所有信号连接，防止旧信号触发新对象
            try:
                self.thread.finished.disconnect()
            except TypeError:
                pass
            if self.thread.isRunning():
                self.thread.quit()
                if not self.thread.wait(2000):
                    self.thread.terminate()
                    self.thread.wait()
            # 手动释放，确保事件循环处理完删除事件
            self.thread.deleteLater()
            self.thread = None

        # 2. 清除解析器未完成的操作
        if self.blf_parser:
            self.blf_parser.deleteLater()
            self.blf_parser = None

    def start_analysing(self, blf_path: str, watching_map: {}, each_frame: bool = False):
        self.each_frame = each_frame

        self.watching_map = watching_map
        self.analyse_results.clear()
        self.last_values.clear()

        self.thread = QThread()
        self.blf_parser = BLFParser(blf_path, need_progress=False)
        self.blf_parser.moveToThread(self.thread)

        self.blf_parser.on_parsing.connect(self.on_parsing, Qt.DirectConnection)
        if self.started:
            self.blf_parser.started.connect(self.on_started)
        if self.finished:
            self.blf_parser.finished.connect(self.on_finished)
        if self.error:
            self.blf_parser.error.connect(self.on_error)

        self.thread.started.connect(self.blf_parser.run)

        # 定义局部清理函数，确保引用正确
        def cleanup():
            if self.thread:
                self.thread.deleteLater()
                self.thread = None
            if self.blf_parser:
                self.blf_parser.deleteLater()
                self.blf_parser = None

        self.thread.finished.connect(cleanup)
        self.thread.start()

    def on_started(self):
        self.started()

    def on_parsing(self, can_message: Message, start_timestamp: float):
        can_id = can_message.arbitration_id
        # 由于 py 的 can 库中，会以 0 作为基准，他们通常会在 blf 的基础上减一，所以这里的显示加上一即可
        can_channel = str(can_message.channel + 1)
        for direction, signal in self.watching_map.get(can_id, []):
            if not signal:
                return

            try:
                timestamp = can_message.timestamp
                data_bytes = list(can_message.data)
                start_bit = signal.start_bit
                bit_length = signal.bit_length
                factor = signal.factor
                offset = signal.offset
                result = MessageParser.parse_signal(signal.format, data_bytes, start_bit, bit_length, factor, offset)
            except ValueError as e:
                # 信号定义超出数据长度，可记录日志或跳过
                print_warn(f"Warning: {e}")
                continue

            if self.each_frame:
                self.__parsing_frame__(start_timestamp, timestamp, direction, can_channel, signal.signal_name, result,
                                       signal.cycle_time)
            else:
                self.__parsing_value__(start_timestamp, timestamp, direction, can_channel, signal.signal_name, result)

    def on_finished(self):
        print_debug(f"Analyse finished.")
        self.finished(self.analyse_results, self.each_frame)

    def on_error(self, error: str):
        self.error(error)

    def __parsing_frame__(self, start_timestamp: float, timestamp: float, direction: str, channel: str,
                          signal_name: str, values: SignalValue, cycle_time: float = 0.0):
        # 每一帧都需要，不用管值是否一样
        relative_timestamp = f"{timestamp - start_timestamp:.6f}"
        self.analyse_results.append(FrameResult(relative_timestamp, self.__timestamp_to_beijing_(timestamp), channel,
                                                direction, signal_name, values.raw_value, values.physical_value,
                                                cycle_time))

    def __parsing_value__(self, start_timestamp: float, timestamp: float, direction: str, channel: str,
                          signal_name: str, values: SignalValue):
        key = (direction, signal_name, channel)
        if key in self.last_values:
            old_raw, old_physical = self.last_values[key]
            new_raw, new_physical = values.raw_value, values.physical_value

            # 判断 raw 值是否变化（可根据需求改为判断 physical 值）
            if new_raw == old_raw:
                return  # 值未变化，直接忽略

            # 值发生变化，构造显示文本
            raw_display = f"{old_raw}->{new_raw}"
            physical_display = f"{old_physical:.6f}->{new_physical:.6f}"
        else:
            # 第一次出现，直接显示当前值
            raw_display = str(values.raw_value)
            physical_display = f"{values.physical_value:.6f}"
        # 更新记录
        self.last_values[key] = (values.raw_value, values.physical_value)

        relative_timestamp = f"{timestamp - start_timestamp:.6f}"
        self.analyse_results.append(ValueResult(relative_timestamp, self.__timestamp_to_beijing_(timestamp), channel,
                                                direction, signal_name, raw_display, physical_display))

    def __timestamp_to_beijing_(self, timestamp: float, fmt: str = "%Y-%m-%d %H:%M:%S.%f") -> str:
        # 将时间戳转为 UTC 时间的 datetime 对象
        dt_utc = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        # 转换为北京时区
        dt_beijing = dt_utc.astimezone(BEIJING_TIMEZONE)
        # 格式化字符串
        return dt_beijing.strftime(fmt)
