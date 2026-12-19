"""Articulated poses for the bundled seated tabby, in 115 × 194 sprite units."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QLinearGradient, QPolygonF


def _ease(x):
    x = min(1., max(0., x))
    return x * x * (3 - 2 * x)


def _turn(p, x, y, angle):
    p.translate(x, y)
    p.rotate(angle)
    p.translate(-x, -y)


def _draw(p, pixmap, bounds, clip):
    p.save()
    p.setClipPath(clip, Qt.IntersectClip)
    p.drawPixmap(bounds, pixmap, QRectF(pixmap.rect()))
    p.restore()


def _eyes(p, closed):
    if closed <= 0:
        return
    p.save()
    p.setOpacity(closed)
    for x, angle in ((22, 24), (43, -24)):
        p.save()
        _turn(p, x, 42, angle)
        lid = QPainterPath()
        lid.moveTo(x - 6, 42)
        lid.cubicTo(x - 4, 35, x + 5, 36, x + 6, 42)
        lid.cubicTo(x + 4, 48, x - 5, 48, x - 6, 42)
        p.fillPath(lid, QColor("#886749"))
        line = QPainterPath()
        line.moveTo(x - 6, 41)
        line.quadTo(x, 46, x + 6, 41)
        p.strokePath(line, QPen(QColor("#241911"), 1.8, Qt.SolidLine, Qt.RoundCap))
        p.restore()
    p.restore()


def _flank(p, frame, base, elbow=None):
    bounds = QRectF(0, 0, 188, 204)
    p.save()
    p.translate(-41, -10)
    flank = QPainterPath()
    flank.moveTo(68, 111)
    flank.lineTo(93, 109)
    flank.lineTo(109, 142)
    flank.lineTo(89, 189)
    flank.lineTo(68, 194)
    flank.closeSubpath()
    p.save()
    p.setClipRect(QRectF(68, 109, 42, 68))
    p.fillPath(flank, QColor("#755437"))
    p.restore()
    _draw(p, frame, bounds, flank)
    p.restore()
    if elbow is not None:
        # Keep the shoulder connected while covering the baked-in raised elbow.
        shoulder = QPainterPath()
        shoulder.moveTo(28, 94)
        shoulder.lineTo(66, 94)
        shoulder.quadTo(66, 116, elbow.x() + 7, elbow.y() + 2)
        shoulder.lineTo(elbow.x() - 9, elbow.y() + 2)
        shoulder.lineTo(28, 111)
        shoulder.closeSubpath()
        _draw(p, base, QRectF(0, 0, 115, 194), shoulder)


def _wave_joints(u):
    """Project the foreleg toward the viewer. Positive depth points out of the screen."""
    shoulder = _ease(u / .28) * _ease((1 - u) / .3)
    bend = _ease((u - .045) / .25) * _ease((.94 - u) / .26)
    wrist = _ease((u - .09) / .22) * _ease((.935 - u) / .22)
    beat = min(1., max(0., (u - .31) / .38))
    sway = math.sin(math.tau * 2 * beat) * math.sin(math.pi * beat) ** .5
    elbow = QPointF(46 + 10 * shoulder, 127 - 14 * shoulder)
    # The elbow flexes in depth, not sideways across the image plane.
    flex = math.radians(9 + 128 * bend)
    dx = -6 + 20 * bend + 3 * sway
    carpus = elbow + QPointF(dx, math.sqrt(42**2 - dx**2) * math.cos(flex))
    toe_x = -2 + 6 * wrist + 3 * sway
    paw = carpus + QPointF(toe_x, math.sqrt(11**2 - toe_x**2) * math.cos(math.radians(19 + 140 * wrist)))
    return elbow, carpus, paw, wrist


def _polygon(p, color, *vertices):
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawPolygon(QPolygonF([QPointF(x,y) for x,y in vertices]))

def _sheet(p, angle, layer, line=-1):
    # Perspective projection of a leaf bending around the bound edge.
    def point(x,y):
        a = angle + .24 * math.sin(angle) * (1-x)
        curl = math.sin(x * math.pi) * 3
        return QPointF(x * (32 + y*6) * math.cos(a),
                       (y-1)*21 - (4*x+curl)*abs(math.cos(a)) - 28*x*math.sin(a) + layer)
    def edge(path,y,rev=False):
        for i in range(17):
            path.lineTo(point(1-i/16 if rev else i/16,y))
    path=QPainterPath(point(0,0))
    edge(path,0)
    edge(path,1,True)
    path.closeSubpath()
    if layer==5:
        p.fillPath(path,QColor('#214486'))
        p.strokePath(path,QPen(QColor('#142a55'),2.9,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
        return
    if layer>0:
        p.fillPath(path,QColor('#ddad69' if layer==3 else '#f0c88b'))
        p.strokePath(path,QPen(QColor('#ab7744'),.6))
        return
    g=QLinearGradient(point(0,0),point(1,0))
    g.setColorAt(0,QColor('#cb9f68'))
    g.setColorAt(.22,QColor('#ffe5ad'))
    g.setColorAt(.76,QColor('#fffae2'))
    g.setColorAt(1,QColor('#ffe2a6'))
    p.fillPath(path,g)
    p.strokePath(path,QPen(QColor('#dfb779'),.65))
    for i in range(4):
        y=.23+i*.175
        path=QPainterPath(point(.18,y))
        for k in range(4, (13,17,15,11)[i]):
            path.lineTo(point(k/20,y))
        active=i==line
        p.strokePath(path,QPen(QColor('#427bca' if active else '#a98259'),1.65 if active else .94,Qt.SolidLine,Qt.RoundCap))

def _book(p, cycle, alpha, angle):
    p.save()
    p.translate(32,183+8*(1-alpha))
    p.setOpacity(alpha)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(8,10,19,95))
    p.drawEllipse(QRectF(-39,0,78,10))

    line = int((cycle - .44) / .32) if .44 <= cycle < 3 else -1
    for layer in (5, 3, 1, 0):
        for side in (0, math.pi):
            _sheet(p, side, layer, line - 4 if side == 0 else line)
    _polygon(p, '#c04333', (-27,-2), (-20,-2), (-21,10), (-24,7), (-28,10))
    if 0 < angle < math.pi:
        _sheet(p, angle, 0)
    p.restore()


def _page_turn(cycle, opened):
    reach = opened * _ease((cycle - 2.56) / .49) * _ease((4.32 - cycle) / .58)
    angle = math.pi * _ease((cycle - 3.05) / .83)
    # Hook the page near its upper outside edge, then let it fall under gravity.
    contact = min(angle, 2.25)
    x = 32 + 25 * math.cos(contact)
    y = 157 - 19 * math.sin(contact)
    rest = QPointF(38 + 7 * opened, 178 - 22 * opened)
    paw = rest + (QPointF(x, y) - rest) * reach
    elbow = QPointF(46 + 3 * opened + (x - 40) * .32 * reach, 127 - 3 * opened - 8 * reach)
    wrist = paw + QPointF(2 + (38 - x) * .22 * reach, -10 + 4 * reach)
    return angle, (elbow, wrist, paw, 0.)


def _read_eyes(p, scan, depth):
    p.save()
    p.setOpacity(depth)
    for x, angle in ((22, 18), (43, -18)):
        p.save()
        _turn(p, x, 42, angle)
        eye = QPainterPath()
        eye.moveTo(x-6, 41)
        eye.quadTo(x, 40.5, x+6, 41)
        eye.quadTo(x, 50.5, x-6, 41)
        p.fillPath(eye, QColor('#a38953'))
        p.strokePath(eye, QPen(QColor('#322317'), 1.2))
        p.setClipPath(eye)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#191710'))
        dx = (scan-.5)*3.2
        p.drawEllipse(QPointF(x+dx,45), 2.6, 3.4)
        p.setBrush(QColor('#ffedbc'))
        p.drawEllipse(QPointF(x+dx-.7,43.1), .6, .6)
        p.restore()
    p.restore()


def _foreleg(p, base, frame, joints, reading=None):
    elbow, wrist, paw, turn = joints
    _flank(p, frame, base, elbow)
    if reading:
        _book(p, *reading)
    axis = wrist - elbow
    length = math.hypot(axis.x(), axis.y())
    p.save()
    p.translate(elbow)
    p.rotate(math.degrees(math.atan2(-axis.x(), axis.y())))
    # The visible length shortens as the forearm points at the viewer.
    shaft = QPainterPath()
    shaft.moveTo(-11, 0)
    shaft.cubicTo(-11, -13, 11, -13, 11, 0)
    shaft.lineTo(8, length)
    shaft.cubicTo(8, length + 9, -8, length + 9, -8, length)
    shaft.closeSubpath()
    p.setClipPath(shaft)
    p.save()
    p.scale(1, (length + 18) / 60)
    p.rotate(-8)
    p.drawPixmap(QRectF(-46, -127, 115, 194), base, QRectF(base.rect()))
    p.restore()
    if axis.y() < 0:
        p.setOpacity(_ease(-axis.y() / 14))
        p.scale(1, (length + 18) / 49)
        p.rotate(148)
        p.drawPixmap(QRectF(-95, -116, 188, 204), frame, QRectF(frame.rect()))
    p.restore()

    p.save()
    p.translate(paw)
    p.rotate(12 * (paw.x() - wrist.x() - 2) * turn)
    toes = QPainterPath()
    toes.addEllipse(QRectF(-10, -10, 20, 20))
    _draw(p, base, QRectF(-38, -178, 115, 194), toes)
    pads = _ease((turn - .52) / .34)
    if pads:
        p.setOpacity(pads)
        _draw(p, frame, QRectF(-117, -80, 188, 204), toes)
    p.restore()


def _groom_paw(p, frame, lift, angle, elbow, grooming):
    bounds = QRectF(0, 0, 188, 204)
    p.save()
    p.translate(47 + elbow * 7, 129 - (11 if grooming else 23) * elbow)
    p.rotate(angle)
    # Foreshortening as the elbow folds and the forepaw passes the chest.
    reach = 1 - (.38 if grooming else .22) * math.sin(math.pi * lift)
    p.scale(1, reach)
    p.translate(-95, -116)
    arm = QPainterPath()
    arm.moveTo(81, 114)
    arm.cubicTo(83, 102, 104, 100, 106, 79)
    arm.cubicTo(110, 60, 135, 65, 126, 86)
    arm.cubicTo(118, 100, 111, 126, 98, 131)
    arm.cubicTo(89, 134, 78, 124, 81, 114)
    _draw(p, frame, bounds, arm)
    if grooming:
        # The top of the paw faces out as the cat curls its wrist towards its chin.
        p.translate(117, 81)
        p.rotate(48)
        p.translate(-63, -107)
        fur = QPainterPath()
        fur.addEllipse(QRectF(52, 96, 22, 23))
        _draw(p, grooming, bounds, fur)
    p.restore()


def _cue(p, state, t):
    """Small nonverbal cues beside the ear, never across the eyes."""
    p.save()
    p.translate(79, 32)
    p.setPen(Qt.NoPen)
    if state == "success" and t < 1.4:
        p.setBrush(QColor("#ffdb76"))
        for x, y, delay, size in ((0, 0, 0, 8), (13, -10, .17, 5), (14, 8, .32, 4)):
            r = size * max(0, math.sin((t - delay) * math.pi / 1.05))
            star = QPainterPath()
            star.moveTo(x, y-r)
            for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                star.quadTo(x, y, x + dx*r, y + dy*r)
            p.drawPath(star)
    elif state == "speaking":
        p.setPen(QPen(QColor("#85daff"), 2, Qt.SolidLine, Qt.RoundCap))
        for i in range(3):
            h = 3 + 4 * abs(math.sin(t * 10 + i * 2))
            p.drawLine(QPointF(i * 5, 15 - h), QPointF(i * 5, 15 + h))
    elif state in ("partial_error", "error") and t < 2:
        p.setPen(QPen(QColor("#ffbc71"), 2.7, Qt.SolidLine, Qt.RoundCap))
        p.translate(6, -4 * abs(math.sin(t * 6)) * math.exp(-t))
        p.rotate(12)
        if state == "partial_error":
            hook = QPainterPath()
            hook.moveTo(-4, -4)
            hook.cubicTo(-4, -11, 8, -10, 3, -3)
            hook.quadTo(0, -1, 0, 1)
            p.drawPath(hook)
        else:
            p.drawLine(0, -8, 0, 1)
        p.drawPoint(0, 6)
    p.restore()


def paint_tabby(p, sprite):
    state, action = sprite._state, sprite.current_action
    t = sprite.pose_seconds
    u = sprite._action_phase / 80
    gesture = action in ("wave", "lick_paw")
    lift = _ease((u - .045) / .23) * _ease((.94 - u) / .24) if gesture else 0
    elbow = _ease((u - .015) / .23) * _ease((.92 - u) / .24)
    beat = min(1., max(0., (u - .26) / .45))
    wave = math.sin(4 * math.pi * beat) * (1 - .42 * beat)
    licking = action == "lick_paw"
    reading = _ease(sprite.book_open) if not action else 0.
    cycle = sprite.read_seconds % 4.48
    angle, joints = _page_turn(cycle, reading) if reading else (0, None)
    scan = _ease((cycle - .44) / 2.5) - _ease((cycle - 3.05) / .83)
    tilt = nod = mouth = 0.
    blink = max(0., 1 - abs(t % 5.6 - 3.2) / .11)
    if state == "ocr":
        tilt = -7 * _ease(t * 4) + 3 * math.sin(t * 5)
        nod = 2 * _ease(t * 4)
    elif reading:
        tilt = (-5 + 10 * scan) * reading
        nod = (8.5 + .8 * math.sin(cycle * 4.9) - 2 * math.sin(angle)) * reading
    elif state == "success":
        nod = -3 * math.sin(min(t * 5, math.pi)) + 2 * math.sin(min(t * 10, math.tau))
    elif state == "partial_error":
        tilt = 12 * _ease(t * 3) * _ease((1.7 - t) * 2)
    elif state == "error":
        tilt = math.sin(14 * t) * 9 * math.exp(-2 * t)
        nod = 4 * _ease(t * 3)
    elif state == "speaking":
        mouth = max(0, math.sin(t * 19) * .75 + math.sin(t * 9) * .45)
        nod = 1.6 * math.sin(t * 9)
    if action == "blink":
        blink = _ease(u * 32) * _ease((.115 - u) * 32)
    if gesture:
        lean = _ease(u / .25) * _ease((1 - u) / .25)
        tilt = (-3 if licking else -7 + 1.5 * wave) * lean
        nod = (4 + 2 * wave if licking else -1 + wave * .6) * lean
        blink = 0

    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(sprite.width() / 2, sprite.height() - 3)
    p.scale(sprite._user_scale, sprite._user_scale)
    if action == "jump":
        p.translate(0, -14 * math.sin(math.pi * sprite._action_phase / 24))
    p.translate(-57.5, -194)
    base = sprite._art.base
    bounds = QRectF(0, 0, 115, 194)
    body = QPainterPath()
    body.addRect(QRectF(0, 57, 115, 137))
    tail = QPainterPath()
    tail.moveTo(62, 194)
    tail.lineTo(69, 181)
    tail.lineTo(101, 171)
    tail.lineTo(115, 171)
    tail.lineTo(115, 194)
    tail.closeSubpath()
    cut = QPainterPath()
    cut.addRect(QRectF(62, 177, 55, 20))
    body = body.subtracted(tail.intersected(cut))
    if lift or reading:
        leg = QPainterPath()
        leg.moveTo(28, 108)
        leg.lineTo(56, 106)
        leg.lineTo(48, 191)
        leg.lineTo(28, 191)
        leg.closeSubpath()
        body = body.subtracted(leg)
    _draw(p, base, bounds, body)
    p.save()
    _turn(p, 104, 173, 3 + 4 * math.sin(t * 2.2))
    _draw(p, base, bounds, tail)
    p.restore()

    p.save()
    p.translate(0, nod + .65 * math.sin(t * 2))
    _turn(p, 32, 64, tilt)
    head = QPainterPath()
    head.addRect(QRectF(0, 0, 65, 68))
    twitch = max(0, 1 - abs(t % 6.9 - 1.65) / .22)
    if twitch and not action:
        ear = QPainterPath()
        ear.addRect(QRectF(0, 0, 21, 19))
        head = head.subtracted(ear)
        p.save()
        _turn(p, 14, 18, -11 * twitch)
        _draw(p, base, bounds, ear)
        p.restore()
    _draw(p, base, bounds, head)
    if reading:
        _read_eyes(p, scan, reading)
    _eyes(p, blink)
    if mouth > 0 or licking and lift > .92:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#321b17"))
        p.drawEllipse(QPointF(32, 60), 3.3, 3 * mouth + .5)
        if licking and lift > .92:
            p.setBrush(QColor("#df8b84"))
            p.drawEllipse(QPointF(33, 62), 2.4, lift * (3 + wave))
    p.restore()
    if lift or reading:
        frame = sprite._frame_animations["wave"]["frames"][2]
        if reading:
            _foreleg(p, base, frame, joints, (cycle, reading, angle))
        elif licking:
            _flank(p, frame, base)
            angle = (1 - lift) * 160 + lift * (305 + wave * 3)
            _groom_paw(p, frame, lift, angle, elbow, sprite._frame_animations["lick_paw"]["frames"][4])
        else:
            _foreleg(p, base, frame, _wave_joints(u))
    if not action:
        _cue(p, state, t)
    p.restore()
