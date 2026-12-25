"""Shared desktop table sizing, alignment and result presentation."""
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QTableWidget, QTableWidgetItem,
)


def cell(value, tooltip=None):
    item = QTableWidgetItem(str(value))
    item.setTextAlignment(Qt.AlignCenter)
    item.setToolTip(str(value) if tooltip is None else tooltip)
    return item


def column_widths(total, weights, minimums):
    widths = list(minimums)
    free = set(range(len(weights)))
    remaining = total
    while free:
        scale = remaining / sum(weights[i] for i in free)
        narrow = {i for i in free if weights[i] * scale < minimums[i]}
        if not narrow:
            for i in free:
                widths[i] = int(weights[i] * scale)
            widths[max(free, key=weights.__getitem__)] += total - sum(widths)
            break
        remaining -= sum(minimums[i] for i in narrow)
        free -= narrow
    return widths


class WrappedCell(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        # Qt's default hint can omit the stylesheet padding when wrapping.
        width = max(1, opt.widget.columnWidth(index.column()) - 24)
        if opt.fontMetrics.horizontalAdvance(opt.text) > width or "\n" in opt.text:
            bounds = opt.fontMetrics.boundingRect(0, 0, width, 100000,
                                                   Qt.TextWordWrap | Qt.TextWrapAnywhere, opt.text)
            size.setHeight(max(size.height(), bounds.height() + 16))
        return size


class DataTable(QTableWidget):
    def __init__(self, headers, weights, minimums, *, compact=False):
        super().__init__(0, len(headers))
        self.weights = weights
        self.minimums = minimums
        self.setHorizontalHeaderLabels(headers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setWordWrap(not compact)
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignCenter)
        header.setSectionResizeMode(QHeaderView.Fixed)
        rows = self.verticalHeader()
        rows.hide()
        rows.setMinimumSectionSize(40)
        rows.setDefaultSectionSize(40)
        if not compact:
            self.setItemDelegate(WrappedCell(self))
            rows.setSectionResizeMode(QHeaderView.ResizeToContents)
        self.setStyleSheet("""
            QTableWidget {background:white;alternate-background-color:#f4f8fc;
                border:1px solid #d5e1ed;border-radius:8px;padding:4px;
                selection-background-color:#deedff;selection-color:#133f70}
            QHeaderView::section {background:#e9f0f8;color:#294969;
                font-weight:bold;border:none;padding:10px 4px}
            QTableWidget::item {padding:6px 8px;border:none}
            QTableWidget::item:selected {background:#deedff;color:#133f70}
        """)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        header = self.horizontalHeader()
        minimums = [max(n, header.sectionSizeHint(i)) for i, n in enumerate(self.minimums)]
        for i, width in enumerate(column_widths(self.viewport().width(), self.weights, minimums)):
            self.setColumnWidth(i, width)
        if self.wordWrap():
            self.verticalHeader().resizeSections()


class QuantityDelegate(QStyledItemDelegate):
    def displayText(self, value, locale):
        return "—" if value == "未获取" else super().displayText(value, locale)


def status_colors(status):
    if status in ("通过", "已模拟", "已核实"):
        return "#09684d", "#daf4e9"
    if any(key in status for key in ("异常", "超时", "失败", "未读全")):
        return "#ad2927", "#ffe5e3"
    if any(key in status for key in ("暂缓", "缺件", "核实", "未满", "跳过")):
        return "#924600", "#ffefd3"
    if status in ("查询中", "核对中", "已查到 · 待分批", "已计划", "执行中"):
        return "#164fa5", "#daeaff"
    return "#465970", "#e8edf3"


class StatusDelegate(WrappedCell):
    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        fg, bg = status_colors(text)
        width = opt.fontMetrics.horizontalAdvance(text) + 24
        if width > opt.rect.width() - 8 or "\n" in text:
            return super().paint(painter, option, index)
        opt.text = ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        height = opt.fontMetrics.height() + 6
        rect = QRectF(0, 0, width, height)
        rect.moveCenter(QRectF(opt.rect).center())
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(bg))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(rect, 6, 6)
        painter.setFont(opt.font)
        painter.setPen(QColor(fg))
        painter.drawText(rect, Qt.AlignCenter, text)
        painter.restore()
