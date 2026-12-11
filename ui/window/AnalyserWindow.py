from typing import List

from PyQt5.QtCore import Qt, QSize, QCoreApplication, QTimer
from PyQt5.QtWidgets import QHeaderView, QTableWidgetItem, QPushButton, QStyle, QWidget, QVBoxLayout, \
    QLabel, QTableWidget, QMessageBox, QCheckBox, QStackedWidget, QSizePolicy

from core.AnalyseHelper import AnalyseHelper, ValueResult, AbstractResult
from core.Util import print_error, trigger_file_select, FileType
from core.entity.SignalData import SignalData
from core.format.Format import Format
from core.parser.DBCParser import DBCParser
from ui.dialog.AnalyseDialog import AnalyseDialog
from ui.page.Analyser import Ui_AnalyserWidget
from ui.page.Home import Ui_MainWindow
from ui.widget.WaveformChartWidget import WaveformChartWidget
from ui.window.SubWindow import SubWindow, apply_table_column_ratios

INDEX_WATCHING_CAN_ID = 0
INDEX_WATCHING_FORMAT = 1
INDEX_WATCHING_DIRECTION = 2
INDEX_WATCHING_SIGNAL_NAME = 3
INDEX_WATCHING_START_BIT = 4
INDEX_WATCHING_BIT_LENGTH = 5
INDEX_WATCHING_FACTOR = 6
INDEX_WATCHING_OFFSET = 7
INDEX_WATCHING_REMOVE = 8
INDEX_WATCHING_SUM = INDEX_WATCHING_REMOVE + 1

WATCHING_COLUMN_RATIOS = {
    INDEX_WATCHING_CAN_ID: 1,
    INDEX_WATCHING_FORMAT: 1,
    INDEX_WATCHING_DIRECTION: 1,
    INDEX_WATCHING_SIGNAL_NAME: 4,
    INDEX_WATCHING_START_BIT: 1,
    INDEX_WATCHING_BIT_LENGTH: 1,
    INDEX_WATCHING_FACTOR: 1,
    INDEX_WATCHING_OFFSET: 1,
    INDEX_WATCHING_REMOVE: 1,
}

INDEX_RESULT_TIMESTAMP = 0
INDEX_RESULT_CHANNEL = 1
INDEX_RESULT_DIRECTION = 2
INDEX_RESULT_SIGNAL_NAME = 3
INDEX_RESULT_RAW_VALUE = 4
INDEX_RESULT_PHYSICAL_VALUE = 5
INDEX_RESULT_SUM = INDEX_RESULT_PHYSICAL_VALUE + 1

RESULT_COLUMN_RATIOS = {
    INDEX_RESULT_TIMESTAMP: 8,
    INDEX_RESULT_CHANNEL: 2,
    INDEX_RESULT_DIRECTION: 2,
    INDEX_RESULT_SIGNAL_NAME: 9,
    INDEX_RESULT_RAW_VALUE: 3,
    INDEX_RESULT_PHYSICAL_VALUE: 6,
}

KEY_FOR_REMOVE_BUTTON = "SignalName"
# 关注列表中保存报文周期的数据角色（毫秒）
KEY_FOR_CYCLE_TIME = Qt.UserRole

# 绝对时间戳
TIMESTAMP_MODE_ABS = 0
# 相对时间戳
TIMESTAMP_MODE_REL = 1

# 非分析模式
RESULT_MODE_NONE = 0
# 按帧分析
RESULT_MODE_FRAME = 1
# 按值分析
RESULT_MODE_VALUE = 2

# 结果区域：表格
INDEX_RESULT_VIEW_TABLE = 0
# 结果区域：方波图
INDEX_RESULT_VIEW_CHART = 1


class AnalyserWindow(SubWindow):
    def __init__(self, main_ui: Ui_MainWindow):
        super().__init__(main_ui)

        self.helper = AnalyseHelper()
        # 注册回调
        self.helper.register_callbacks(started=self.on_start, finished=self.on_finished, error=self.on_error)

        self.result_dialog = None
        self.channel_checkboxes = []

        self._watching_map = {}  # can_id -> list[str, SignalData]
        self._analyse_result: List[AbstractResult] = list()
        self._showing_list: List[AbstractResult] = list()

        self._timestamp_mode = TIMESTAMP_MODE_ABS
        self._result_mode = RESULT_MODE_NONE

        # 设置 ui 类
        self.ui = Ui_AnalyserWidget()
        self.ui.setupUi(self)
        self.setup_table()
        self.__setup_result_views__()

        self.ui.addButton.clicked.connect(self.on_add_signal)
        self.ui.browseButton.clicked.connect(self.on_browse_clicked)
        self.ui.analyseValueButton.clicked.connect(self.on_analyse_value)
        self.ui.analyseValueButton.setEnabled(False)
        self.ui.analyseFrameButton.clicked.connect(self.on_analyse_frame)
        self.ui.analyseFrameButton.setEnabled(False)
        self.ui.toggleTimestampRelative.toggled.connect(self.on_timestamp_mode_switched)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 窗口大小改变时重新应用列宽
        QTimer.singleShot(200, self.__apply_tables_column_ratios__)

    def closeEvent(self, event):
        self.helper.on_close_event()
        event.accept()

    def on_language_changed(self):
        self.ui.retranslateUi(self)
        # 设置表标题
        self.__setup_table_header__()
        # 刷新动态创建的通道复选框文案
        self.__retranslate_channel_filters__()
        # 刷新方波图工具栏的悬停提示
        self.chartResult.retranslate()

    def mark_as_required(self) -> List[QLabel]:
        return [self.main_ui.labelFormat, self.main_ui.labelCanId, self.main_ui.labelStartBit,
                self.main_ui.labelBitLength, self.main_ui.labelFactor, self.main_ui.labelOffset]

    def setup_table(self):
        # 信号关注表
        self.ui.tableWatch.setColumnCount(INDEX_WATCHING_SUM)
        # 设置行高、不显示行标题
        self.ui.tableWatch.verticalHeader().setDefaultSectionSize(32)
        self.ui.tableWatch.verticalHeader().setVisible(False)
        # 始终显示滚动条
        self.ui.tableWatch.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        # 配置列标题属性
        header = self.ui.tableWatch.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setFixedHeight(32)
        # 禁止表格编辑
        self.ui.tableWatch.setEditTriggers(QTableWidget.NoEditTriggers)

        # 分析结果表
        self.ui.tableResult.setColumnCount(INDEX_RESULT_SUM)
        # 设置行高、不显示行标题
        self.ui.tableResult.verticalHeader().setDefaultSectionSize(32)
        self.ui.tableResult.verticalHeader().setVisible(False)
        # 始终显示滚动条
        self.ui.tableResult.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        # 配置列标题属性
        header = self.ui.tableResult.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setFixedHeight(28)
        # 禁止表格编辑
        self.ui.tableResult.setEditTriggers(QTableWidget.NoEditTriggers)

        # 设置表标题
        self.__setup_table_header__()

        # 延迟应用一次初始列宽
        QTimer.singleShot(0, self.__apply_tables_column_ratios__)

    def __setup_result_views__(self):
        # 结果表格与方波图占用同一块区域，通过堆叠控件按分析模式切换显示
        self.chartResult = WaveformChartWidget(self)
        self.resultViewStack = QStackedWidget(self)
        size_policy = QSizePolicy(QSizePolicy.Minimum, QSizePolicy.Expanding)
        size_policy.setVerticalStretch(1)
        self.resultViewStack.setSizePolicy(size_policy)

        self.ui.gridLayout.removeWidget(self.ui.tableResult)
        self.resultViewStack.addWidget(self.ui.tableResult)
        self.resultViewStack.addWidget(self.chartResult)
        self.ui.gridLayout.addWidget(self.resultViewStack, 7, 0, 1, 8)
        self.resultViewStack.setCurrentIndex(INDEX_RESULT_VIEW_TABLE)

    def on_add_signal(self):
        try:
            self.__add_signal_inner__()
            self.__update_analyse_enable__()
        except Exception as exception:
            QMessageBox.critical(self, "Add signal got exception.", str(exception))

    def on_browse_clicked(self):
        file_path = trigger_file_select(self, FileType.BLF)
        if file_path:
            self.ui.filePathEdit.setText(file_path)
            self.__update_analyse_enable__()

    def on_analyse_value(self):
        self.__on_analyse_in_mode__(RESULT_MODE_VALUE)

    def on_analyse_frame(self):
        self.__on_analyse_in_mode__(RESULT_MODE_FRAME)

    def on_timestamp_mode_switched(self, is_checked: bool):
        self._timestamp_mode = TIMESTAMP_MODE_REL if is_checked else TIMESTAMP_MODE_ABS
        # 切换时间戳的显示，不用刷新缓存的显示列表。因为用的就是当前正在显示的列表
        self.__refresh_result__(self._showing_list, self._result_mode, False)

    def on_channel_filter_changed(self, state):
        self.__apply_channel_filter__()

    def on_start(self):
        self.__update_progress_text__()

        watching_list = self.__get_watching_list__()
        self._watching_map.clear()
        for signal in watching_list:
            self._watching_map.setdefault(signal.can_id, []).append((signal.direction, signal))

        self.ui.tableResult.setRowCount(0)
        self.chartResult.clear_chart()

    def on_finished(self, results: List[AbstractResult], each_frame: bool):
        # 默认使用绝对时间
        self.ui.toggleTimestampRelative.setChecked(False)

        self._analyse_result.clear()
        self._analyse_result.extend(results)
        self.__update_channel_filter_options__(results)

        self.__refresh_result__(self._analyse_result, RESULT_MODE_FRAME if each_frame else RESULT_MODE_VALUE, True)

        if self.result_dialog:
            self.result_dialog.set_text(self.tr("Succeed！"), is_finished=True)

    def on_error(self, error_msg):
        if self.result_dialog:
            self.result_dialog.set_text(error_msg, is_finished=True, is_error=True)

    def __setup_table_header__(self):
        # 设置列标题
        self.ui.tableWatch.setHorizontalHeaderLabels([
            "CAN_ID",
            self.tr("Format"), self.tr("Direction"), self.tr("SignalName"), self.tr("StartBit"), self.tr("BitLength"),
            self.tr("Factor"), self.tr("Offset"), self.tr("Remove")
        ])
        # 设置列标题
        self.ui.tableResult.setHorizontalHeaderLabels([
            self.tr("Timestamp"), self.tr("Channel"), self.tr("Direction"), self.tr("SignalName"), self.tr("RawValue"),
            self.tr("PhysicalValue")
        ])

    def __apply_tables_column_ratios__(self):
        self.__apply_watching_column_ratios__()
        self.__apply_result_column_ratios__()

    def __apply_watching_column_ratios__(self):
        apply_table_column_ratios(self.ui.tableWatch, WATCHING_COLUMN_RATIOS)

    def __apply_result_column_ratios__(self):
        apply_table_column_ratios(self.ui.tableResult, RESULT_COLUMN_RATIOS)

    def __add_signal_inner__(self):
        # 1.1 获取矩阵信息
        _, signal_data = self.get_and_check_if_parameters_legal()
        if not signal_data.signal_name:
            raise ValueError("Signal Name can't be null.")
        direction = self.ui.comboDirection.currentText()

        # 2.1 新增一行
        row = self.ui.tableWatch.rowCount()
        self.ui.tableWatch.insertRow(row)
        # 2.2 填充新增行的数据
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_CAN_ID, QTableWidgetItem(f"0x{signal_data.can_id}"))
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_FORMAT, QTableWidgetItem(Format.get_short(signal_data.format)))
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_DIRECTION, QTableWidgetItem(direction))
        name_item = QTableWidgetItem(signal_data.signal_name)
        # 报文周期从 DBC 中查询，随行数据一起保存，供绘制方波图时判断是否丢帧
        name_item.setData(KEY_FOR_CYCLE_TIME, self.__query_cycle_time__(signal_data.can_id))
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_SIGNAL_NAME, name_item)
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_START_BIT, QTableWidgetItem(str(signal_data.start_bit)))
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_BIT_LENGTH, QTableWidgetItem(str(signal_data.bit_length)))
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_FACTOR, QTableWidgetItem(str(signal_data.factor)))
        self.ui.tableWatch.setItem(row, INDEX_WATCHING_OFFSET, QTableWidgetItem(str(signal_data.offset)))
        # 2.3 显示删除按钮
        remove_icon = self.style().standardIcon(QStyle.SP_TrashIcon)

        remove_button = QPushButton()
        remove_button.setObjectName("removeButton")
        remove_button.setIcon(remove_icon)
        remove_button.setIconSize(QSize(16, 16))
        # 单独编写样式，因为全局样式的原因，只设置高和宽不会生效
        remove_button.setStyleSheet("""
            QPushButton#removeButton {
                min-height: 0px;
                max-height: 24px;
                height: 24px;
                padding: 0px;
                margin: 0px;
                border: none;
            }
        """)
        remove_button.setFixedSize(64, 24)
        remove_button.setProperty(KEY_FOR_REMOVE_BUTTON, signal_data.signal_name)
        remove_button.clicked.connect(lambda checked, button=remove_button: self.__remove_signal_inner__(button))
        remove_container = QWidget()
        vbox = QVBoxLayout(remove_container)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.addWidget(remove_button, alignment=Qt.AlignCenter)
        self.ui.tableWatch.setCellWidget(row, INDEX_WATCHING_REMOVE, remove_container)

        if row == 1:
            # 表格内容第一次添加时，重新应用列宽
            QTimer.singleShot(0, self.__apply_watching_column_ratios__)

    def __remove_signal_inner__(self, button: QPushButton):
        signal_name = button.property(KEY_FOR_REMOVE_BUTTON)
        if not signal_name:
            print_error(f"Illegal signal name to remove.")
            return

        for row in range(self.ui.tableWatch.rowCount()):
            item = self.ui.tableWatch.item(row, INDEX_WATCHING_SIGNAL_NAME)
            if item and item.text() == signal_name:
                self.ui.tableWatch.removeRow(row)
                self.__update_analyse_enable__()
                break

    def __on_analyse_in_mode__(self, frame_mode: int):
        blf_path = self.__get_blf_path__()
        if not blf_path:
            return

        # 1. 关闭旧对话框（如果存在）
        if self.result_dialog:
            self.result_dialog.accept()
            self.result_dialog = None

        # 2. 记录当前分析模式，并切换到对应的结果展示区域（表格 / 方波图）
        self._result_mode = frame_mode
        if frame_mode == RESULT_MODE_FRAME:
            self.resultViewStack.setCurrentIndex(INDEX_RESULT_VIEW_CHART)
        else:
            self.resultViewStack.setCurrentIndex(INDEX_RESULT_VIEW_TABLE)

        # 3. 解析前的准备
        self.helper.prepare_analysing()
        # 强制处理事件，确保所有清理信号已处理
        QCoreApplication.processEvents()
        # 创建对话框
        self.result_dialog = AnalyseDialog(self)
        self.result_dialog.set_text(self.tr("File analysing..."))
        self.result_dialog.prepare_blf_path(self.ui.filePathEdit.text().strip())
        self.result_dialog.show()

        # 4. 启用分析
        self.helper.start_analysing(blf_path, self._watching_map, frame_mode == RESULT_MODE_FRAME)

    def __apply_channel_filter__(self):
        selected_channels = self.__get_selected_channels__()
        if not selected_channels:
            filtered_results = []
        else:
            filtered_results = [result for result in self._analyse_result if result.channel in selected_channels]

        self.__refresh_result__(filtered_results, self._result_mode, True)

    def __update_progress_text__(self):
        self.result_dialog.set_text(self.tr("Analysing..."))

    def __get_blf_path__(self) -> str:
        return self.ui.filePathEdit.text().strip()

    def __get_watching_list__(self) -> List[SignalData]:
        watching_list = []
        for row in range(self.ui.tableWatch.rowCount()):
            row_data = []
            for col in range(self.ui.tableWatch.columnCount()):
                item = self.ui.tableWatch.item(row, col)
                if item is not None:
                    row_data.append(item.text())
                else:
                    row_data.append("")
            # 跳过完全空的行
            if any(row_data):
                signal_data = self.__from_table_row__(row_data)
                signal_data.cycle_time = self.__get_row_cycle_time__(row)
                if signal_data.cycle_time <= 0:
                    # 兜底：DBC 可能在添加信号之后才加载，这里按 CAN ID 再查一次
                    signal_data.cycle_time = self.__query_cycle_time__(signal_data.can_id)
                watching_list.append(signal_data)
        return watching_list

    def __get_row_cycle_time__(self, row: int) -> float:
        item = self.ui.tableWatch.item(row, INDEX_WATCHING_SIGNAL_NAME)
        if item is None:
            return 0.0
        try:
            return float(item.data(KEY_FOR_CYCLE_TIME) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def __query_cycle_time__(can_id_text) -> float:
        # 关注列表中的 CAN ID 以十六进制文本保存，这里统一转换成整数再查询
        if isinstance(can_id_text, int):
            return DBCParser.query_cycle_time(can_id_text)
        try:
            can_id = int(str(can_id_text).strip(), 16)
        except (TypeError, ValueError):
            return 0.0
        return DBCParser.query_cycle_time(can_id)

    def __refresh_result__(self, showing_list: List[AbstractResult], frame_mode: int, update_showing_list: bool):
        if frame_mode not in (RESULT_MODE_FRAME, RESULT_MODE_VALUE):
            print_error(f"Illegal frame mode of: {frame_mode}.")
            return

        self._result_mode = frame_mode
        if frame_mode == RESULT_MODE_FRAME:
            self.__refresh_result_chart__(showing_list, update_showing_list)
        else:
            self.__refresh_result_table__(showing_list, update_showing_list)

    def __refresh_result_chart__(self, showing_list: List[AbstractResult], update_showing_list: bool):
        if update_showing_list:
            self._showing_list = showing_list

        self.resultViewStack.setCurrentIndex(INDEX_RESULT_VIEW_CHART)
        self.chartResult.clear_chart()
        self.chartResult.update_chart(showing_list, self._timestamp_mode == TIMESTAMP_MODE_ABS)

    def __refresh_result_table__(self, showing_list: List[AbstractResult], update_showing_list: bool):
        if update_showing_list:
            self._showing_list = showing_list

        self.resultViewStack.setCurrentIndex(INDEX_RESULT_VIEW_TABLE)

        # 禁用表格更新，一次性创建需要的条目
        self.ui.tableResult.setUpdatesEnabled(False)
        self.ui.tableResult.setRowCount(len(showing_list))

        is_absolute_timestamp = self._timestamp_mode == TIMESTAMP_MODE_ABS
        for row, result in enumerate(showing_list):
            if not isinstance(result, ValueResult):
                continue

            # Timestamp
            timestamp = result.timestamp if is_absolute_timestamp else result.rel_timestamp
            time_item = QTableWidgetItem(timestamp)
            time_item.setTextAlignment(Qt.AlignCenter)
            self.ui.tableResult.setItem(row, INDEX_RESULT_TIMESTAMP, time_item)
            # Channel
            channel_item = QTableWidgetItem(result.channel)
            channel_item.setTextAlignment(Qt.AlignCenter)
            self.ui.tableResult.setItem(row, INDEX_RESULT_CHANNEL, channel_item)
            # Direction
            direction_item = QTableWidgetItem(result.direction)
            direction_item.setTextAlignment(Qt.AlignCenter)
            self.ui.tableResult.setItem(row, INDEX_RESULT_DIRECTION, direction_item)
            # SignalName
            name_item = QTableWidgetItem(result.signal_name)
            name_item.setTextAlignment(Qt.AlignCenter)
            self.ui.tableResult.setItem(row, INDEX_RESULT_SIGNAL_NAME, name_item)
            # RawValue
            raw_item = QTableWidgetItem(result.raw_display)
            raw_item.setTextAlignment(Qt.AlignCenter)
            self.ui.tableResult.setItem(row, INDEX_RESULT_RAW_VALUE, raw_item)
            # PhysicalValue
            physical_item = QTableWidgetItem(result.physical_display)
            physical_item.setTextAlignment(Qt.AlignCenter)
            self.ui.tableResult.setItem(row, INDEX_RESULT_PHYSICAL_VALUE, physical_item)

        # 刷新表格，恢复更新
        self.ui.tableResult.setUpdatesEnabled(True)
        self.ui.tableResult.viewport().update()

        QTimer.singleShot(0, self.__apply_result_column_ratios__)

    def __from_table_row__(self, row_data: list) -> SignalData:
        # 从表格一行数据（字符串列表）创建实例。row_data 顺序与按照 INDEX_XXX 来匹配
        can_id_str = row_data[INDEX_WATCHING_CAN_ID].strip()
        if can_id_str.lower().startswith("0x"):
            can_id = int(can_id_str, 16)  # 支持十六进制（如 "0x123"）或十进制
        else:
            can_id = int(can_id_str, 0)  # 自动识别 0x 或十进制
        fmt = Format.get_format(row_data[INDEX_WATCHING_FORMAT])

        signal_data = SignalData(fmt, can_id, row_data[INDEX_WATCHING_DIRECTION].strip(),
                                 row_data[INDEX_WATCHING_SIGNAL_NAME].strip(), int(row_data[INDEX_WATCHING_START_BIT]),
                                 int(row_data[INDEX_WATCHING_BIT_LENGTH]), float(row_data[INDEX_WATCHING_FACTOR]),
                                 float(row_data[INDEX_WATCHING_OFFSET]))
        return signal_data

    def __get_selected_channels__(self) -> []:
        selected_channels = []
        for channel, checkbox in self.channel_checkboxes:
            if checkbox.isChecked():
                selected_channels.append(channel)
        return selected_channels

    def __update_channel_filter_options__(self, results: List[AbstractResult]):
        # 清空旧的通道复选框
        while self.ui.channelFilterLayout.count():
            item = self.ui.channelFilterLayout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self.channel_checkboxes.clear()

        # 获取所有唯一通道
        channels = sorted({result.channel for result in results})

        # 为每个通道创建复选框，默认勾选
        for channel in channels:
            checkbox = QCheckBox(self.__channel_filter_text__(channel))
            checkbox.setChecked(True)
            checkbox.setStyleSheet("margin-left: 16px;")
            checkbox.stateChanged.connect(self.on_channel_filter_changed)
            self.ui.channelFilterLayout.addWidget(checkbox)
            self.channel_checkboxes.append((channel, checkbox))

    def __retranslate_channel_filters__(self):
        # 通道复选框是运行时动态创建的，retranslateUi 覆盖不到，需要手动刷新文案
        for channel, checkbox in self.channel_checkboxes:
            checkbox.setText(self.__channel_filter_text__(channel))

    def __channel_filter_text__(self, channel: str) -> str:
        return f"{self.tr('Channel')}-{channel}"

    def __update_analyse_enable__(self):
        watching_row_count = self.ui.tableWatch.rowCount()
        blf_file_path = self.__get_blf_path__()
        if watching_row_count and blf_file_path:
            self.ui.analyseValueButton.setEnabled(True)
            self.ui.analyseFrameButton.setEnabled(True)
        else:
            self.ui.analyseValueButton.setEnabled(False)
            self.ui.analyseFrameButton.setEnabled(False)
