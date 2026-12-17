"""Render the compiled desktop resources and check actual changed pixels."""
import csv
import os
from pathlib import Path

from PySide6.QtCore import QRect, QResource, QUrl, qVersion
from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication, QImage, QPainter
from PySide6.QtQuick import QQuickView

HERE = Path(__file__).resolve().parents[1]
OUT = HERE / "output"
REFERENCE = HERE.parents[1] / "FLASH/graphics/output/internal/1201.png"
TEXT = ("speed", "speedUnit", "tripTitle", "tripValue")


def outside_mask(image, reference):
    if image.isNull() or image.size() != reference.size():
        raise ValueError("Expected the original MCU sign dimensions")
    return [(x, y) for y in range(image.height()) for x in range(image.width())
            if image.pixelColor(x, y).alpha() and not reference.pixelColor(x, y).alpha()]


def check_box(frame, base, box, name):
    if not frame.rect().contains(box) or frame.copy(box) == base.copy(box):
        raise ValueError(f"{name}: missing or outside screen")
    # Restore the permitted region. Every other pixel must be unchanged.
    diff = frame.copy()
    painter = QPainter(diff)
    painter.setCompositionMode(QPainter.CompositionMode_Source)
    painter.drawImage(box, base, box)
    painter.end()
    if diff != base:
        raise ValueError(f"{name}: pixels outside {box}")


def main():
    os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                      QT_SCALE_FACTOR="1", QT_QPA_FONTDIR=str(Path(os.environ["WINDIR"]) / "Fonts"))
    app = QGuiApplication([])
    for file in ("segoeui.ttf", "segoeuib.ttf"):
        if QFontDatabase.addApplicationFont(str(Path(os.environ["QT_QPA_FONTDIR"]) / file)) < 0:
            raise RuntimeError(file)
    app.setFont(QFont("Segoe UI"))
    view = QQuickView()
    if not QResource.registerResource(str(OUT / "cluster.rcc")):
        raise RuntimeError("Missing cluster.rcc")
    view.setSource(QUrl("qrc:/sx11/Cluster.qml"))
    if view.status() != QQuickView.Ready:
        raise RuntimeError(view.errors())
    root = view.rootObject()
    view.show()
    original = QImage(str(REFERENCE))
    sign = QImage(":/sx11/assets/Roadworks.png")
    overflow = outside_mask(sign, original)
    if overflow:
        raise ValueError(f"1201: {len(overflow)} pixels outside MCU mask, first {overflow[0]}")
    rows = []

    def render():
        for _ in range(4):
            app.processEvents()
        return view.grabWindow()

    def item(name):
        return root.findChild(type(root), name)

    def capture(name, day, kph, rpm, visible):
        for key, value in dict(daylight=day, speedKmh=kph, engineRpm=rpm, signVisible=visible).items():
            assert root.setProperty(key, value)
        frame = render()
        assert frame.rect() == QRect(0, 0, 1920, 480)
        assert item("speed").property("text") == str(kph)
        assert abs(item("rpmFill").width() - 350 * min(max(rpm, 0), 8000) / 8000) < .01
        assert item("roadworks").isVisible() == visible
        for key in TEXT:
            obj = item(key)
            box = QRect(round(obj.x()), round(obj.y()), round(obj.width()), round(obj.height()))
            if obj.property("contentWidth") > box.width() or obj.property("contentHeight") > box.height():
                raise ValueError(f"{key}: font metrics exceed {box}")
            obj.setVisible(False)
            base = render()
            obj.setVisible(True)
            check_box(frame, base, box, key)
            rows.append((name, key, box.width(), box.height(), obj.property("contentWidth"),
                         obj.property("contentHeight")))
        if visible:
            root.setProperty("signVisible", False)
            base = render()
            root.setProperty("signVisible", True)
            check_box(frame, base, QRect(932, 58, 56, 56), "1201")
            painter = QPainter(base)
            painter.drawImage(932, 58, sign)
            painter.end()
            assert frame == base, "Unexpected sign composition"
        assert frame.save(str(OUT / (name + ".png")))
        print(qVersion(), name, frame.size())

    capture("day", True, 86, 3150, True)
    capture("night", False, 120, 6000, False)
    capture("zero", True, 0, 0, False)
    capture("max", False, 240, 8000, True)
    speed = item("speed")
    box = QRect(round(speed.x()), round(speed.y()), round(speed.width()), round(speed.height()))
    speed.setVisible(False)
    base = render()
    speed.setVisible(True)
    for kph in range(241):
        root.setProperty("speedKmh", kph)
        frame = render()
        assert speed.property("text") == str(kph)
        check_box(frame, base, box, str(kph))
    print("Speed: 0..240 passed")
    with (OUT / "bounds.csv").open("w", newline="", encoding="utf8") as report:
        writer = csv.writer(report)
        writer.writerow(("frame", "field", "width", "height", "contentWidth", "contentHeight"))
        writer.writerows(rows)
    print("1201: no pixels outside MCU mask. Text boxes checked:", len(rows))


if __name__ == "__main__":
    main()
