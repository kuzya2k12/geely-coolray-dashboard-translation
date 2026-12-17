import QtQuick

Rectangle {
    id: panel
    width: 1920
    height: 480
    property int speedKmh: 86
    property int engineRpm: 3150
    property bool daylight: true
    property bool signVisible: true
    property color accent: daylight ? "#086291" : "#59dfcc"
    property color ink: daylight ? "#12243a" : "#edf6ff"
    color: daylight ? "#d2e6f9" : "#0b1827"

    Image {
        id: background
        anchors.fill: parent
        visible: panel.daylight
        source: "assets/Day.png"
    }
    Text {
        id: speed
        objectName: "speed"
        x: 92
        y: 69
        width: 410
        height: 236
        font.pixelSize: 176
        font.bold: true
        text: panel.speedKmh.toString()
        color: panel.ink
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }
    Text {
        id: speedUnit
        objectName: "speedUnit"
        x: 92
        y: 305
        width: 410
        height: 48
        text: "км/ч"
        color: panel.ink
        font.pixelSize: 34
        horizontalAlignment: Text.AlignHCenter
    }
    Rectangle {
        id: rpmTrack
        x: 122
        y: 369
        width: 350
        height: 14
        color: panel.daylight ? "#a4bed5" : "#304763"
        Rectangle {
            id: rpmFill
            objectName: "rpmFill"
            width: rpmTrack.width * Math.max(0, Math.min(panel.engineRpm, 8000)) / 8000
            height: rpmTrack.height
            color: panel.accent
        }
    }
    Image {
        id: roadworks
        objectName: "roadworks"
        x: 932
        y: 58
        width: 56
        height: 56
        visible: panel.signVisible
        source: "assets/Roadworks.png"
    }
    Text {
        id: tripTitle
        objectName: "tripTitle"
        x: 1310
        y: 132
        width: 520
        height: 64
        text: "Пробег за поездку"
        color: panel.ink
        font.pixelSize: 42
    }
    Rectangle {
        x: 1310
        y: 202
        width: 452
        height: 2
        color: panel.accent
    }
    Text {
        id: tripValue
        objectName: "tripValue"
        x: 1310
        y: 219
        width: 520
        height: 95
        text: "128,4 км"
        color: panel.ink
        font.pixelSize: 68
        font.bold: true
    }
}
