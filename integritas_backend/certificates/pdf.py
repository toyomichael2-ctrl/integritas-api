"""The certificate as a one-page A4 landscape PDF."""
from io import BytesIO

from django.conf import settings
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

TEAL = HexColor('#17867f')
TEAL_BRIGHT = HexColor('#2abab1')
TEAL_DEEP = HexColor('#0c4e4a')
TEAL_LIGHT = HexColor('#6fe0d7')
INK = HexColor('#0b1f1d')
INK_2 = HexColor('#3c5552')
INK_3 = HexColor('#6c817e')
RULE = HexColor('#cfe3e0')


def verify_url(cert):
    base = getattr(settings, 'PUBLIC_SITE_URL', 'https://www.theintegritas.org').rstrip('/')
    return f"{base}/verify?id={cert.uuid}"


def _fit(text, font, size, max_width, min_size):
    """Largest size up to `size` at which the text fits the width."""
    while size > min_size and stringWidth(text, font, size) > max_width:
        size -= 1
    return size


def _wrap(text, font, size, max_width):
    words, lines, line = text.split(), [], ''
    for w in words:
        trial = f"{line} {w}".strip()
        if stringWidth(trial, font, size) <= max_width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines


def render(cert):
    buf = BytesIO()
    w, h = landscape(A4)
    c = canvas.Canvas(buf, pagesize=(w, h))
    c.setTitle(f"Integritas Certificate {cert.uuid}")
    c.setAuthor('Integritas')
    c.setSubject(f"Certificate of completion: {cert.course_title}")

    # Frame
    c.setFillColor(white)
    c.rect(0, 0, w, h, stroke=0, fill=1)
    c.setStrokeColor(TEAL)
    c.setLineWidth(1.6)
    c.rect(28, 28, w - 56, h - 56, stroke=1, fill=0)
    c.setStrokeColor(RULE)
    c.setLineWidth(0.6)
    c.rect(36, 36, w - 72, h - 72, stroke=1, fill=0)

    # Brand: the orb and wordmark, as on the site
    cx, cy, r = 84, h - 86, 15
    c.saveState()
    p = c.beginPath()
    p.circle(cx, cy, r)
    c.clipPath(p, stroke=0, fill=0)
    c.radialGradient(cx - 5, cy + 5, r * 1.6, (TEAL_LIGHT, TEAL_BRIGHT, TEAL, TEAL_DEEP), (0, 0.35, 0.7, 1), extend=True)
    c.restoreState()
    c.setFillColor(INK)
    c.setFont('Helvetica-Bold', 13)
    c.drawString(cx + r + 10, cy - 4.5, 'I N T E G R I T A S')

    mid = w / 2
    usable = w - 200

    c.setFillColor(TEAL)
    c.setFont('Helvetica', 11)
    c.drawCentredString(mid, h - 168, 'C E R T I F I C A T E   O F   C O M P L E T I O N')

    c.setFillColor(INK_2)
    c.setFont('Times-Italic', 15)
    c.drawCentredString(mid, h - 214, 'This certifies that')

    name = cert.learner_name or 'Learner'
    size = _fit(name, 'Times-Roman', 44, usable, 24)
    c.setFillColor(INK)
    c.setFont('Times-Roman', size)
    c.drawCentredString(mid, h - 268, name)
    c.setStrokeColor(TEAL)
    c.setLineWidth(0.8)
    c.line(mid - 150, h - 284, mid + 150, h - 284)

    c.setFillColor(INK_2)
    c.setFont('Times-Italic', 15)
    c.drawCentredString(mid, h - 318, 'has completed the course')

    title_size = 22
    lines = _wrap(cert.course_title or '', 'Times-Bold', title_size, usable)
    if len(lines) > 2:
        title_size = 18
        lines = _wrap(cert.course_title or '', 'Times-Bold', title_size, usable)[:3]
    c.setFillColor(INK)
    c.setFont('Times-Bold', title_size)
    y = h - 352
    for line in lines:
        c.drawCentredString(mid, y, line)
        y -= title_size + 6

    # Footer: date and ID on the left, verification on the right
    issued = cert.issued_at.strftime('%-d %B %Y') if cert.issued_at else ''
    c.setFillColor(INK_3)
    c.setFont('Helvetica', 8)
    c.drawString(72, 112, 'DATE OF ISSUE')
    c.drawString(72, 80, 'CERTIFICATE ID')
    c.setFillColor(INK)
    c.setFont('Helvetica', 11)
    c.drawString(72, 98, issued)
    c.setFont('Courier', 10)
    c.drawString(72, 66, str(cert.uuid))

    url = verify_url(cert)
    qr = QrCodeWidget(url)
    qr.barFillColor = INK
    x0, y0, x1, y1 = qr.getBounds()
    side = 74
    d = Drawing(side, side, transform=[side / (x1 - x0), 0, 0, side / (y1 - y0), 0, 0])
    d.add(qr)
    renderPDF.draw(d, c, w - 72 - side, 56)
    c.setFillColor(INK_3)
    c.setFont('Helvetica', 8)
    c.drawRightString(w - 72 - side - 12, 112, 'VERIFY THIS CERTIFICATE')
    c.setFillColor(INK)
    c.setFont('Helvetica', 9)
    c.drawRightString(w - 72 - side - 12, 98, url.replace('https://', ''))

    c.showPage()
    c.save()
    return buf.getvalue()
