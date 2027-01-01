"""Editor preview: video plus live text / picture / GIF layers drawn over it."""
from __future__ import annotations

from PySide6.QtCore import QSizeF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QMovie, QPainter, QPen, QPixmap
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (QFrame, QGraphicsPixmapItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView)


class PreviewView(QGraphicsView):
    def __init__(self):
        self._scene = QGraphicsScene()
        super().__init__(self._scene)
        self.setBackgroundBrush(QColor("#000000"))
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        self.setMinimumHeight(260)
        self.W, self.H = 1280, 720
        self.video = QGraphicsVideoItem()
        self.video.setSize(QSizeF(self.W, self.H))
        self.scene().addItem(self.video)
        self.scene().setSceneRect(0, 0, self.W, self.H)
        self.video.nativeSizeChanged.connect(self._native)
        self.items: list = []          # (layer, graphics item, movie or None)
        self.layers: list = []

    # -- geometry
    def set_video_size(self, w: int, h: int):
        if w > 0 and h > 0 and (w, h) != (self.W, self.H):
            self.W, self.H = w, h
            self.video.setSize(QSizeF(w, h))
            self.scene().setSceneRect(0, 0, w, h)
            self.set_layers(self.layers)
            self.fit()

    def _native(self, size):
        if size.isValid() and not size.isEmpty():
            self.set_video_size(int(size.width()), int(size.height()))

    def fit(self):
        self.fitInView(self.scene().sceneRect(), Qt.KeepAspectRatio)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit()

    def showEvent(self, e):
        super().showEvent(e)
        self.fit()

    # -- layers
    def set_layers(self, layers: list):
        for _l, it, mv in self.items:
            mv and mv.stop()
            self.scene().removeItem(it)
        self.items, self.layers = [], list(layers)
        W, H = self.W, self.H
        for k, l in enumerate(layers):
            mv = None
            if l.kind == "text":
                it = QGraphicsSimpleTextItem(l.text or " ")
                f = QFont("Segoe UI")
                f.setBold(True)
                f.setPixelSize(max(8, int(H * l.size)))
                it.setFont(f)
                it.setBrush(QBrush(QColor(l.color)))
                it.setPen(QPen(QColor(0, 0, 0, 220), max(1.0, H * l.size / 14)) if l.outline else QPen(Qt.NoPen))
                br = it.boundingRect()
                it.setPos(W * l.x - br.width() / 2, H * l.y - br.height() / 2)
            else:
                it = QGraphicsPixmapItem()
                it.setTransformationMode(Qt.SmoothTransformation)
                w = max(8, int(W * l.size))

                def put(pm, it=it, l=l, w=w):
                    if pm.isNull():
                        return
                    pm = pm.scaledToWidth(w, Qt.SmoothTransformation)
                    it.setPixmap(pm)
                    it.setPos(self.W * l.x - pm.width() / 2, self.H * l.y - pm.height() / 2)

                if l.path.lower().endswith(".gif"):
                    mv = QMovie(l.path)
                    mv.frameChanged.connect(lambda _n, mv=mv, put=put: put(mv.currentPixmap()))
                    mv.start()
                else:
                    put(QPixmap(l.path))
            it.setZValue(10 + k)
            self.scene().addItem(it)
            self.items.append((l, it, mv))

    def set_time(self, t: float):
        for l, it, _mv in self.items:
            it.setVisible(l.start <= t <= l.end)
