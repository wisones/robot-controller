# src/map_widget.py
import math
from PyQt5.QtWidgets import QLabel
from PyQt5.QtCore import pyqtSignal, Qt, QRectF, QPointF
from PyQt5.QtGui import QPixmap, QPainter, QColor, QPen, QBrush, QFont, QPolygonF

class MapWidget(QLabel):
    # 信号：鼠标点击时发射像素坐标 (x, y)
    map_clicked = pyqtSignal(int, int)
    # 信号：鼠标移动时发射世界坐标 (wx, wy)
    mouse_moved = pyqtSignal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background-color: #2d2d2d; border: 1px solid #555;")
        self.setText("暂无地图数据\n请先连接机器人并加载地图")
        self.setWordWrap(True)
        self.setScaledContents(False)   # 关闭自动缩放，我们自己绘制
        self.setMouseTracking(True)     # 启用鼠标跟踪

        # ---------- 背景地图 ----------
        self._bg_pixmap = None          # QPixmap 原始地图图片
        self.map_img_width = 0          # 图像的像素尺寸
        self.map_img_height = 0

        # ---------- 地图元数据 ----------
        self.map_resolution = None      # 米/像素
        self.map_origin_x = 0.0         # 地图左下角世界坐标 X
        self.map_origin_y = 0.0         # 地图左下角世界坐标 Y

        # ---------- 激光扫描点云 ----------
        self.scan_points = []           # 每个元素为 (wx, wy) 世界坐标

        # ---------- 机器人位姿 ----------
        self.robot_x = None
        self.robot_y = None
        self.robot_theta = 0.0          # 弧度

        # ---------- 目标点 ----------
        self.goal_points = []           # 每个元素为 (wx, wy) 世界坐标
        self.remaining_goals = None     # None 表示选点预览，空列表表示导航结束
        self.global_path = []
        self._global_path_progress = (0, 0.0)

    # ==================== 鼠标事件 ====================
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.pos()
            self.map_clicked.emit(pos.x(), pos.y())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """鼠标移动时发射世界坐标"""
        if self.map_resolution is not None and self._bg_pixmap:
            pos = event.pos()
            wx, wy = self._pixel_to_world(pos.x(), pos.y())
            if wx is not None:
                self.mouse_moved.emit(wx, wy)
        super().mouseMoveEvent(event)

    def _pixel_to_world(self, pixel_x, pixel_y):
        """将像素坐标转换为世界坐标，返回 (wx, wy) 或 (None, None)"""
        if not self._bg_pixmap or self.map_resolution is None:
            return None, None

        widget_w = self.width()
        widget_h = self.height()
        img_w = self.map_img_width
        img_h = self.map_img_height

        if img_w <= 0 or img_h <= 0:
            return None, None

        scale = min(widget_w / img_w, widget_h / img_h)
        offset_x = (widget_w - img_w * scale) / 2.0
        offset_y = (widget_h - img_h * scale) / 2.0

        col = (pixel_x - offset_x) / scale
        row = (pixel_y - offset_y) / scale

        # 检查是否在地图范围内
        if col < 0 or col >= img_w or row < 0 or row >= img_h:
            return None, None

        resolution = self.map_resolution
        origin_x = self.map_origin_x
        origin_y = self.map_origin_y

        wx = col * resolution + origin_x
        wy = (img_h - row) * resolution + origin_y

        return wx, wy

    # ==================== 外部调用接口 ====================
    def set_map_from_bytes(self, data: bytes):
        """从二进制图片数据加载背景地图"""
        pixmap = QPixmap()
        if pixmap.loadFromData(data):
            self._bg_pixmap = pixmap
            self.map_img_width = pixmap.width()
            self.map_img_height = pixmap.height()
            self.setText("")            # 清除占位文字
            self.update()
        else:
            # 加载失败保留原样
            pass

    def set_map_meta(self, meta: dict):
        """设置地图元数据：RESOLUTION, ORIGIN_X, ORIGIN_Y"""
        self.map_resolution = meta.get("RESOLUTION", None)
        self.map_origin_x = meta.get("ORIGIN_X", 0.0)
        self.map_origin_y = meta.get("ORIGIN_Y", 0.0)

    def set_scan_points(self, points: list):
        """设置激光扫描点云（世界坐标列表）"""
        self.scan_points = points
        self.update()

    def set_robot_pose(self, x: float, y: float, theta: float):
        """设置机器人位姿（世界坐标，弧度）"""
        self.robot_x = x
        self.robot_y = y
        self.robot_theta = theta
        self._advance_global_path()
        self.update()

    def set_goal_points(self, points: list):
        """设置目标点列表，每个元素为 (wx, wy)"""
        self.goal_points = points
        if self.remaining_goals == []:
            self.remaining_goals = None
        self.update()

    def set_navigation_goals(self, remaining_goals):
        """更新导航中的待到达点，首个点是当前目标。"""
        self.remaining_goals = remaining_goals
        self.global_path = []
        self._global_path_progress = (0, 0.0)
        self.update()

    def set_global_path(self, points: list):
        """更新当前导航路段的底盘规划路径。"""
        if points == self.global_path:
            return
        self.global_path = points
        self._global_path_progress = (0, 0.0)
        self._advance_global_path()
        self.update()

    def _robot_position(self):
        if self.robot_x is not None and self.robot_y is not None:
            return self.robot_x, self.robot_y
        return None

    def _advance_global_path(self):
        position = self._robot_position()
        if position is None or len(self.global_path) < 2:
            return

        robot_x, robot_y = position
        start_index, start_fraction = self._global_path_progress
        best_distance = math.inf
        # 将位姿投影到剩余折线，避免重复上报或位姿抖动恢复已经走过的路径。
        for index in range(start_index, len(self.global_path) - 1):
            x, y = self.global_path[index]
            end_x, end_y = self.global_path[index + 1]
            dx, dy = end_x - x, end_y - y
            length_squared = dx * dx + dy * dy
            if length_squared == 0:
                continue
            fraction = ((robot_x - x) * dx + (robot_y - y) * dy) / length_squared
            minimum = start_fraction if index == start_index else 0.0
            fraction = max(minimum, min(1.0, fraction))
            distance = math.hypot(robot_x - (x + dx * fraction), robot_y - (y + dy * fraction))
            if distance < best_distance:
                best_distance = distance
                self._global_path_progress = (index, fraction)

    def _remaining_global_path(self, position):
        if position is None:
            return self.global_path
        index, fraction = self._global_path_progress
        x, y = self.global_path[index]
        end_x, end_y = self.global_path[index + 1]
        projected = (x + (end_x - x) * fraction, y + (end_y - y) * fraction)
        return [position, projected, *self.global_path[index + 1:]]

    def _draw_route(self, painter, world_to_screen, map_rect):
        goals = self.goal_points if self.remaining_goals is None else self.remaining_goals
        if not goals:
            return

        position = self._robot_position()
        has_global_path = self.remaining_goals is not None and len(self.global_path) >= 2
        preview = goals
        if not has_global_path and position is not None:
            preview = [position, *goals]

        painter.save()
        painter.setClipRect(map_rect)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if len(preview) >= 2:
            painter.setPen(QPen(QColor("#4b78a8"), 2, Qt.DashLine))
            painter.drawPolyline(QPolygonF([world_to_screen(x, y) for x, y in preview]))

        if has_global_path:
            path = self._remaining_global_path(position)
            painter.setPen(QPen(QColor("#0079d1"), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline(QPolygonF([world_to_screen(x, y) for x, y in path]))
        painter.restore()

    # ==================== 核心绘制 ====================
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)   # 大量点不抗锯齿

        # 1. 计算背景地图的显示区域（等比缩放居中）
        scale = 1.0
        offset_x = 0.0
        offset_y = 0.0
        if self._bg_pixmap and self.map_img_width > 0:
            widget_w = self.width()
            widget_h = self.height()
            img_w = self.map_img_width
            img_h = self.map_img_height
            scale = min(widget_w / img_w, widget_h / img_h)
            scaled_w = img_w * scale
            scaled_h = img_h * scale
            offset_x = (widget_w - scaled_w) / 2.0
            offset_y = (widget_h - scaled_h) / 2.0
            target_rect = QRectF(offset_x, offset_y, scaled_w, scaled_h)
            painter.drawPixmap(target_rect, self._bg_pixmap, QRectF(0, 0, img_w, img_h))
        else:
            # 没有地图时只绘制默认文字
            super().paintEvent(event)
            painter.end()
            return

        # 如果没有分辨率，无法继续绘制其他内容
        if self.map_resolution is None:
            painter.end()
            return

        # 常用变量
        resolution = self.map_resolution
        origin_x = self.map_origin_x
        origin_y = self.map_origin_y
        img_h = self.map_img_height

        def world_to_screen(wx, wy):
            col = (wx - origin_x) / resolution
            row = img_h - (wy - origin_y) / resolution
            return QPointF(offset_x + col * scale, offset_y + row * scale)

        # 2. 绘制激光点云（绿色）
        if self.scan_points:
            pen_scan = QPen(QColor(0, 255, 0, 180))
            pen_scan.setWidth(2)
            painter.setPen(pen_scan)
            painter.setBrush(Qt.NoBrush)
            for wx, wy in self.scan_points:
                col = (wx - origin_x) / resolution
                row = img_h - (wy - origin_y) / resolution
                sx = offset_x + col * scale
                sy = offset_y + row * scale
                painter.drawPoint(int(sx), int(sy))

        self._draw_route(painter, world_to_screen, target_rect)

        # 3. 绘制机器人箭头（红色）
        if self.robot_x is not None and self.robot_y is not None:
            painter.save()
            painter.translate(world_to_screen(self.robot_x, self.robot_y))
            # 旋转：屏幕Y轴向下，需反向旋转并补偿90°使箭头默认指向右侧（地图X轴方向）
            painter.rotate(-math.degrees(self.robot_theta) + 90)

            # 箭头尺寸
            arrow_size = 12
            points = [
                QPointF(0, -arrow_size),
                QPointF(-arrow_size/2, arrow_size/2),
                QPointF(arrow_size/2, arrow_size/2)
            ]
            pen_robot = QPen(QColor(255, 0, 0))
            pen_robot.setWidth(2)
            painter.setPen(pen_robot)
            brush_robot = QBrush(QColor(255, 0, 0, 150))
            painter.setBrush(brush_robot)
            painter.drawPolygon(*points)
            painter.restore()

        # 4. 绘制目标点（黄色圆点 + 序号）
        if self.goal_points:
            font = QFont()
            font.setBold(True)
            font.setPixelSize(12)
            painter.setFont(font)
            for i, (gx, gy) in enumerate(self.goal_points):
                point = world_to_screen(gx, gy)

                # 实心圆
                pen_goal = QPen(QColor(255, 140, 0))
                pen_goal.setWidth(3)
                painter.setPen(pen_goal)
                painter.setBrush(QBrush(QColor(255, 140, 0, 200)))
                painter.drawEllipse(point, 8, 8)

                # 序号
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(int(point.x()) - 3, int(point.y()) - 10, str(i + 1))

        painter.end()