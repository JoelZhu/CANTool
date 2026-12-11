import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QColor, QFontInfo, QIcon, QPainter, QPixmap
from PyQt5.QtWidgets import QSizePolicy, QVBoxLayout, QWidget
from matplotlib import rcParams
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.backends.qt_compat import is_pyqt5
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.ticker import FuncFormatter, MaxNLocator

from core.AnalyseHelper import AbstractResult, FrameResult

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
# 显示图例的最大曲线数量，曲线过多时图例会遮挡图形
MAX_LEGEND_GROUPS = 12
LINE_WIDTH = 1.2
# 网格、坐标轴边框相对前景色的浓度
GRID_ALPHA = 0.22
SPINE_ALPHA = 0.45
# 相邻两帧的间隔超过报文周期的该倍数时，认为中间丢帧
GAP_TOLERANCE_RATIO = 1.5
# 每帧标记点的尺寸
MARKER_SIZE = 3.5
# 绘图区域留白（像素），按画布尺寸换算成比例，保证平移时坐标轴区域尺寸不变
Y_AXIS_MARGIN_PX = 82
X_AXIS_MARGIN_PX = 60
# 边距占画布的最大比例，避免窗口过小时绘图区域被挤没
MAX_AXES_MARGIN_RATIO = 0.35
AXES_RIGHT = 0.98
AXES_TOP = 0.97
# x 轴刻度密度：每个刻度预留的像素宽度
X_TICK_SPACING_PX = 120
MIN_X_TICK_COUNT = 4

# 分组键：(channel, direction, signal_name)
GroupKey = Tuple[str, str, str]


@dataclass
class GroupSeries:
    """单个信号（通道 + 方向 + 信号名）的方波数据。"""
    times: List[float] = field(default_factory=list)
    values: List[float] = field(default_factory=list)
    cycle_time: float = 0.0  # 报文周期（毫秒），0 表示未知


class FixedMarginCanvas(FigureCanvasQTAgg):
    """画布尺寸变化时按固定像素重算边距。

    不使用 tight_layout / constrained_layout：它们每次重绘都会根据刻度文本宽度重新排版，
    导致平移时坐标轴区域跟着放大缩小。这里的边距只与画布尺寸有关，平移过程中保持不变。
    """

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.__apply_fixed_margins__(event.size().width(), event.size().height())

    def apply_fixed_margins(self):
        self.__apply_fixed_margins__(self.width(), self.height())

    def __apply_fixed_margins__(self, width: int, height: int):
        width = max(width, 1)
        height = max(height, 1)
        left = min(MAX_AXES_MARGIN_RATIO, Y_AXIS_MARGIN_PX / width)
        bottom = min(MAX_AXES_MARGIN_RATIO, X_AXIS_MARGIN_PX / height)
        self.figure.subplots_adjust(left=left, right=AXES_RIGHT, top=AXES_TOP, bottom=bottom)


class ThemedNavigationToolbar(NavigationToolbar2QT):
    """工具栏图标按主题前景色重新着色（matplotlib 自带图标是纯黑的）。"""

    def __init__(self, canvas, parent, foreground_color_provider: Callable[[], QColor]):
        # 父类构造时会调用 _init_toolbar() -> _icon()，所以先准备好取色回调
        self.__foreground_color_provider = foreground_color_provider
        self._action_images: Dict[str, str] = {}
        super().__init__(canvas, parent)

    def _init_toolbar(self):
        self._action_images = {}
        for text, tooltip_text, image_file, callback in self.toolitems:
            if text is not None:
                self._action_images[callback] = f"{image_file}.png"
        super()._init_toolbar()

        # “Customize”按钮由父类额外创建，不在 toolitems 中，需要单独记录
        for action in self.actions():
            if action.text() == "Customize":
                self._action_images.setdefault("Customize", "qt4_editor_options.png")
                self._actions.setdefault("Customize", action)

        self.retranslate_tooltips()

    def changeEvent(self, event):
        if event.type() == QEvent.LanguageChange:
            self.retranslate_tooltips()
        super().changeEvent(event)

    def retranslate_tooltips(self):
        """按当前语言重新设置悬停提示，切换语言后可再次调用。"""
        tooltips = {
            "home": self.tr("Reset original view"),
            "back": self.tr("Back to previous view"),
            "forward": self.tr("Forward to next view"),
            "pan": self.tr("Pan axes with left mouse, zoom with right"),
            "zoom": self.tr("Zoom to rectangle"),
            "configure_subplots": self.tr("Configure subplots"),
            "save_figure": self.tr("Save the figure"),
            "Customize": self.tr("Edit axis, curve and image parameters"),
        }
        for callback, action in self._actions.items():
            if callback in tooltips:
                action.setToolTip(tooltips[callback])

    def refresh_icons(self):
        for callback, image_name in self._action_images.items():
            action = self._actions.get(callback)
            if action is not None:
                action.setIcon(self._icon(image_name))
        self.update()

    def _icon(self, name):
        if is_pyqt5():
            name = name.replace(".png", "_large.png")
        source = QPixmap(os.path.join(self.basedir, name))
        if source.isNull():
            return QIcon(source)

        # 用前景色覆盖图标像素，保留原图的 alpha 轮廓
        pixmap = QPixmap(source.size())
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.drawPixmap(0, 0, source)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), self.__foreground_color_provider())
        painter.end()

        if hasattr(pixmap, "setDevicePixelRatio"):
            pixmap.setDevicePixelRatio(self.canvas._dpi_ratio)
        return QIcon(pixmap)


class WaveformChartWidget(QWidget):
    """以方波（阶梯线）形式绘制按帧分析的结果。

    每条曲线对应一个信号（按通道、方向、信号名分组），x 轴为相对时间（秒），
    绝对时间模式下刻度会换算成对应的北京时间。
    背景、文字、网格颜色均取自当前主题的调色板，切换主题时会自动重新着色。
    """

    def __init__(self, parent=None):
        super().__init__(parent)

        self._last_results: List[AbstractResult] = []
        self._last_is_absolute = True

        self._figure = Figure(figsize=(6, 3))
        self._canvas = FixedMarginCanvas(self._figure)
        self._canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._axes = self._figure.add_subplot(111)
        self._canvas.apply_fixed_margins()

        # 先确定主题颜色，工具栏创建时即可用前景色绘制图标
        self.__apply_theme__()
        self._toolbar = ThemedNavigationToolbar(self._canvas, self, lambda: self._foreground_color)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._toolbar)
        layout.addWidget(self._canvas, 1)

        self.clear_chart()

    def changeEvent(self, event):
        # 主题切换会重新设置全局样式表，此时需要按新的调色板重新着色
        if event.type() in (QEvent.PaletteChange, QEvent.StyleChange):
            self.__apply_theme__()
            self.update_chart(self._last_results, self._last_is_absolute)
        super().changeEvent(event)

    def retranslate(self):
        """语言切换后刷新工具栏提示文案。"""
        self._toolbar.retranslate_tooltips()

    def clear_chart(self):
        """清空图表并显示占位提示。"""
        self._last_results = []
        self._last_is_absolute = True
        self.__draw_placeholder__("No data")

    def update_chart(self, results: List[AbstractResult], is_absolute_timestamp: bool):
        """根据分析结果刷新方波图。"""
        self._last_results = results
        self._last_is_absolute = is_absolute_timestamp

        groups, base_time = self.__group_results__(results)
        if not groups:
            self.__draw_placeholder__("No data")
            return

        self._axes.clear()
        min_value, max_value = None, None
        for (channel, direction, signal_name), series in groups.items():
            # 超过一个周期仍未收到下一帧，视为丢帧：断开阶梯线，只在有点的地方绘制
            line_times, line_values, marker_times, marker_values = [], [], [], []
            previous_time = None
            cycle_seconds = series.cycle_time / 1000.0 if series.cycle_time > 0 else 0.0
            for time, value in zip(series.times, series.values):
                if previous_time is not None and self.__is_frame_lost__(time - previous_time, cycle_seconds):
                    # 插入 NaN 让阶梯线在此处中断，不绘制跨丢帧区间的连线
                    line_times.append(previous_time)
                    line_values.append(float("nan"))
                line_times.append(time)
                line_values.append(value)
                marker_times.append(time)
                marker_values.append(value)
                previous_time = time

            line, = self._axes.step(line_times, line_values, where="post", linewidth=LINE_WIDTH,
                                    label=f"{signal_name} (CH{channel} {direction})")
            # 每一帧用一个点标记
            self._axes.plot(marker_times, marker_values, linestyle="none", marker="o",
                            markersize=MARKER_SIZE, color=line.get_color())

            low, high = min(series.values), max(series.values)
            min_value = low if min_value is None else min(min_value, low)
            max_value = high if max_value is None else max(max_value, high)

        self._axes.margins(x=0.01)
        if is_absolute_timestamp and base_time is not None:
            self._axes.xaxis.set_major_formatter(
                FuncFormatter(lambda seconds, _: (base_time + timedelta(seconds=seconds))
                              .strftime("%H:%M:%S.%f")[:-3]))
            self.__style_axes__("Time", "Raw Value")
        else:
            self.__style_axes__("Relative Time (s)", "Raw Value")

        # y 轴根据实际数据自适应，避免多比特信号的波形被裁掉
        span = (max_value - min_value) or 1.0
        self._axes.set_ylim(min_value - span * 0.1, max_value + span * 0.1)

        if len(groups) <= MAX_LEGEND_GROUPS:
            legend = self._axes.legend(loc="upper right", fontsize=rcParams["font.size"] - 2,
                                       facecolor=self.__to_rgba__(self._background_color, 0.85),
                                       edgecolor=self.__to_rgba__(self._spine_color), framealpha=0.85)
            for text in legend.get_texts():
                text.set_color(self.__to_rgba__(self._foreground_color))

        self._canvas.draw_idle()

    def __draw_placeholder__(self, message: str):
        self._axes.clear()
        self.__style_axes__("Time (s)")
        self._axes.text(0.5, 0.5, message, transform=self._axes.transAxes, ha="center", va="center",
                        color=self.__to_rgba__(self._foreground_color, 0.55))
        self._canvas.draw_idle()

    def __apply_theme__(self):
        """从当前调色板中取出与主题一致的背景色、前景色，并同步图表字体。"""
        palette = self.palette()
        self._background_color = palette.window().color()
        self._foreground_color = palette.windowText().color()
        self._grid_color = self.__blend__(self._foreground_color, self._background_color, GRID_ALPHA)
        self._spine_color = self.__blend__(self._foreground_color, self._background_color, SPINE_ALPHA)

        self._figure.set_facecolor(self.__to_rgba__(self._background_color))
        self._axes.set_facecolor(self.__to_rgba__(self._background_color))
        self.__apply_font__()

        # 工具栏图标同样使用前景色
        if hasattr(self, "_toolbar"):
            self._toolbar.refresh_icons()

    def __apply_font__(self):
        """让图表字体跟随界面字体（族名与字号）。"""
        font_info = QFontInfo(self.font())
        family = font_info.family()
        if family and self.__is_font_available__(family):
            rcParams["font.family"] = "sans-serif"
            rcParams["font.sans-serif"] = [family] + [name for name in rcParams["font.sans-serif"]
                                                      if name != family]
        point_size = font_info.pointSizeF()
        if point_size > 0:
            rcParams["font.size"] = point_size

    def __style_axes__(self, x_label: str, y_label: Optional[str] = None):
        """在每次 clear() 之后重新套用主题颜色。"""
        self._axes.set_facecolor(self.__to_rgba__(self._background_color))
        self._axes.set_xlabel(x_label, color=self.__to_rgba__(self._foreground_color))
        if y_label:
            self._axes.set_ylabel(y_label, color=self.__to_rgba__(self._foreground_color))
        self._axes.tick_params(colors=self.__to_rgba__(self._foreground_color), which="both")
        for spine in self._axes.spines.values():
            spine.set_color(self.__to_rgba__(self._spine_color))
        self._axes.grid(True, linestyle="--", linewidth=0.6, color=self.__to_rgba__(self._grid_color))
        # 按画布宽度限制 x 轴刻度数量，避免窄窗口下刻度文本互相重叠
        self._axes.xaxis.set_major_locator(MaxNLocator(nbins=self.__x_tick_count__()))

    def __x_tick_count__(self) -> int:
        width = self._canvas.width() or self.width()
        return max(MIN_X_TICK_COUNT, int(width / X_TICK_SPACING_PX))

    @staticmethod
    def __is_font_available__(family: str) -> bool:
        try:
            findfont(FontProperties(family=family), fallback_to_default=False)
            return True
        except ValueError:
            return False

    @staticmethod
    def __blend__(foreground: QColor, background: QColor, ratio: float) -> QColor:
        """按比例混合前景色与背景色，得到弱化的网格 / 边框颜色。"""
        return QColor(round(foreground.red() * ratio + background.red() * (1 - ratio)),
                      round(foreground.green() * ratio + background.green() * (1 - ratio)),
                      round(foreground.blue() * ratio + background.blue() * (1 - ratio)))

    @staticmethod
    def __to_rgba__(color: QColor, alpha: float = 1.0) -> Tuple[float, float, float, float]:
        return color.redF(), color.greenF(), color.blueF(), alpha

    @staticmethod
    def __group_results__(results: List[AbstractResult]) \
            -> Tuple[Dict[GroupKey, GroupSeries], Optional[datetime]]:
        groups: Dict[GroupKey, GroupSeries] = {}
        base_time = None
        for result in results:
            if not isinstance(result, FrameResult):
                continue
            try:
                seconds = float(result.rel_timestamp)
            except (TypeError, ValueError):
                continue

            key = (result.channel, result.direction, result.signal_name)
            series = groups.get(key)
            if series is None:
                series = GroupSeries()
                groups[key] = series
            series.times.append(seconds)
            series.values.append(result.raw_value)
            if series.cycle_time <= 0 and result.cycle_time > 0:
                series.cycle_time = result.cycle_time

            if base_time is None:
                base_time = WaveformChartWidget.__to_base_datetime__(result.timestamp, seconds)
        return groups, base_time

    @staticmethod
    def __is_frame_lost__(delta: float, cycle_seconds: float) -> bool:
        """相邻两帧间隔超过周期的容忍倍数，认为中间发生了丢帧。"""
        if cycle_seconds <= 0:
            return False
        return delta > cycle_seconds * GAP_TOLERANCE_RATIO

    @staticmethod
    def __to_base_datetime__(timestamp: str, seconds: float) -> Optional[datetime]:
        """由某个点的绝对时间戳与相对时间反推出文件起始时间。"""
        try:
            return datetime.strptime(timestamp, TIMESTAMP_FORMAT) - timedelta(seconds=seconds)
        except (TypeError, ValueError):
            return None
