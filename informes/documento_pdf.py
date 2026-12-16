"""PDF de recetas, órdenes de exámenes, certificados, interconsultas e indicaciones del módulo clínico,
para que el paciente los descargue desde el portal (un PDF real funciona en cualquier celular, también en la
app instalada o en el navegador de WhatsApp, donde «Imprimir» del navegador no hace nada).
Los datos vienen de la agenda junto con la copia HTML del documento (registro del portal, campo «datos»)."""
import base64
import io
import re
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

TINTA = colors.HexColor("#1A1A1A")
GRIS = colors.HexColor("#555555")
FONDO = colors.HexColor("#F6F6F6")
ROJO = colors.HexColor("#B00020")

E = {
    "centro": ParagraphStyle("centro", fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=TINTA),
    "contacto": ParagraphStyle("contacto", fontName="Helvetica", fontSize=8.5, leading=11, textColor=GRIS),
    "titulo": ParagraphStyle("titulo", fontName="Helvetica-Bold", fontSize=14, leading=18, textColor=TINTA, spaceBefore=10, spaceAfter=4),
    "anulado": ParagraphStyle("anulado", fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=ROJO),
    "dato": ParagraphStyle("dato", fontName="Helvetica", fontSize=9.5, leading=12.5, textColor=TINTA),
    "texto": ParagraphStyle("texto", fontName="Helvetica", fontSize=10.5, leading=14.5, textColor=TINTA),
    "item": ParagraphStyle("item", fontName="Helvetica", fontSize=10.5, leading=14.5, textColor=TINTA, leftIndent=14, bulletIndent=0),
    "ind": ParagraphStyle("ind", fontName="Helvetica-Oblique", fontSize=9.5, leading=13, textColor=GRIS, leftIndent=14),
    "sub": ParagraphStyle("sub", fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=TINTA, spaceBefore=4),
    "firma": ParagraphStyle("firma", fontName="Helvetica", fontSize=9, leading=12, textColor=TINTA, alignment=1),
    "ver": ParagraphStyle("ver", fontName="Helvetica", fontSize=8.5, leading=11, textColor=GRIS),
    "pie": ParagraphStyle("pie", fontName="Helvetica", fontSize=7.5, leading=10, textColor=GRIS, alignment=1),
}


def _t(x, n=2000):
    return escape(str(x or "")[:n])


def _multilinea(x, n=6000):
    return _t(x, n).replace("\n", "<br/>")


def _imagen(data_uri, alto, ancho_max):
    """Imagen PNG o JPG desde un data URI, escalada para caber en alto × ancho_max; None si no sirve."""
    m = re.match(r"data:image/(png|jpeg);base64,([A-Za-z0-9+/=]+)$", data_uri or "")
    if not m:
        return None
    try:
        crudo = base64.b64decode(m.group(2))
        img = Image(io.BytesIO(crudo))
        esc = min(alto / img.imageHeight, ancho_max / img.imageWidth)
        img.drawHeight, img.drawWidth = img.imageHeight * esc, img.imageWidth * esc
        return img
    except Exception:
        return None


def _logo(html, alto=16 * mm, ancho_max=45 * mm):
    """Logo del centro desde la copia HTML (data URI PNG o JPG); SVG u otros no se dibujan."""
    m = re.search(r'src="(data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=]+)"', html or "")
    return _imagen(m.group(1), alto, ancho_max) if m else None


def _cuerpo(tipo, c):
    p = []
    if tipo == "receta":
        for i, it in enumerate(c.get("items") or [], 1):
            linea = f"<b>{_t(it.get('medicamento'), 200)}</b>"
            if it.get("dosis"):
                linea += " · " + _t(it["dosis"], 120)
            if it.get("via"):
                linea += " · vía " + _t(it["via"], 60)
            det = [it.get("frecuencia"), it.get("duracion") and "por " + str(it["duracion"]),
                   it.get("cantidad") and "cantidad: " + str(it["cantidad"])]
            bloque = [Paragraph(linea, E["item"], bulletText=f"{i}.")]
            if any(det):
                bloque.append(Paragraph(" · ".join(_t(x, 160) for x in det if x), E["item"]))
            if it.get("indicaciones"):
                bloque.append(Paragraph(_multilinea(it["indicaciones"], 600), E["ind"]))
            bloque.append(Spacer(1, 3 * mm))
            p.append(KeepTogether(bloque))
        if c.get("notas"):
            p.append(Paragraph(_multilinea(c["notas"], 2000), E["ind"]))
    elif tipo == "orden":
        area = {"imagenes": "Imagenología", "laboratorio": "Laboratorio"}.get(c.get("area"), "Exámenes")
        p.append(Paragraph(area, E["sub"]))
        for x in c.get("examenes") or []:
            p.append(Paragraph(_t(x, 240), E["item"], bulletText="•"))
        p.append(Spacer(1, 3 * mm))
        if c.get("diagnostico"):
            p.append(Paragraph("<b>Diagnóstico o sospecha:</b> " + _multilinea(c["diagnostico"], 600), E["texto"]))
        if c.get("indicaciones"):
            p.append(Paragraph("<b>Indicaciones:</b> " + _multilinea(c["indicaciones"], 1200), E["texto"]))
    elif tipo == "interconsulta":
        p.append(Paragraph("<b>Se deriva a:</b> " + _t(c.get("especialidad"), 120), E["texto"]))
        p.append(Spacer(1, 2 * mm))
        p.append(Paragraph("<b>Motivo:</b>", E["texto"]))
        p.append(Paragraph(_multilinea(c.get("motivo"), 3000), E["texto"]))
        if c.get("antecedentes"):
            p.append(Spacer(1, 2 * mm))
            p.append(Paragraph("<b>Antecedentes relevantes:</b>", E["texto"]))
            p.append(Paragraph(_multilinea(c["antecedentes"], 3000), E["texto"]))
    else:
        p.append(Paragraph(_multilinea(c.get("texto"), 6000), E["texto"]))
    return p


def generar(d, html=""):
    """d: los «datos» que manda la agenda. Devuelve los bytes del PDF."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=LETTER, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=16 * mm, title=f"{d.get('titulo', 'Documento')} · {d.get('paciente', '')}",
                            author=d.get("profesional", ""), creator="Raxio by MSC26")
    ancho = LETTER[0] - 36 * mm
    h = []
    # Encabezado: logo + centro
    centro = [Paragraph(_t(d.get("centro") or "Centro médico", 120), E["centro"])]
    if d.get("contacto"):
        centro.append(Paragraph(_t(d["contacto"], 200), E["contacto"]))
    logo = _logo(html)
    cab = Table([[logo, centro]] if logo else [[centro]], colWidths=[50 * mm, ancho - 50 * mm] if logo else [ancho])
    cab.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("LINEBELOW", (0, 0), (-1, -1), 1.5, TINTA), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    h += [cab, Paragraph(_t(d.get("titulo") or "Documento", 80).upper(), E["titulo"])]
    if d.get("anulado"):
        h.append(Paragraph("DOCUMENTO ANULADO" + (": " + _t(d.get("anulado_txt"), 300) if d.get("anulado_txt") else ""), E["anulado"]))
        h.append(Spacer(1, 2 * mm))
    # Datos del paciente
    datos = Table([[Paragraph("<b>Paciente:</b> " + _t(d.get("paciente"), 120), E["dato"]),
                    Paragraph("<b>RUT:</b> " + _t(d.get("rut"), 40), E["dato"])],
                   [Paragraph("<b>Edad:</b> " + _t(d.get("edad") or "—", 40), E["dato"]),
                    Paragraph("<b>Fecha:</b> " + _t(d.get("fecha"), 40), E["dato"])]], colWidths=[ancho / 2, ancho / 2])
    datos.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), FONDO), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                               ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    h += [Spacer(1, 2 * mm), datos, Spacer(1, 5 * mm)]
    h += _cuerpo(d.get("tipo"), d.get("contenido") or {})
    # Firma y verificación
    # Bloque de firma: imagen de la firma (si el médico la tiene), la línea y debajo nombre, especialidad y registro
    img = _imagen(d.get("firma_img"), 24 * mm, 70 * mm)
    filas = [[img]] if img else [[Spacer(1, 14 * mm)]]
    filas.append([Paragraph("<b>" + _t(d.get("profesional"), 120) + "</b>", E["firma"])])
    for x in (d.get("especialidad"), d.get("prof_ids")):
        if x:
            filas.append([Paragraph(_t(x, 120), E["firma"])])
    if d.get("firmado"):
        filas.append([Paragraph(f'<font color="#666666" size="8">Firmado electrónicamente el {_t(d["firmado"], 40)}</font>', E["firma"])])
    firma = Table(filas, colWidths=[80 * mm])
    firma.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, 0), "BOTTOM"),
                               ("LINEBELOW", (0, 0), (0, 0), 0.8, TINTA), ("TOPPADDING", (0, 0), (-1, -1), 1),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (0, 0), 2),
                               ("TOPPADDING", (0, 1), (0, 1), 5)]))
    ver = Paragraph(f"Verifique este documento en<br/>{_t(d.get('verificar'), 120)}<br/>código <b>{_t(d.get('codigo'), 20)}</b>", E["ver"])
    pie = Table([[ver, firma]], colWidths=[ancho - 80 * mm, 80 * mm])
    pie.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    h += [Spacer(1, 10 * mm), KeepTogether([pie, Spacer(1, 6 * mm), Paragraph(_t(d.get("pie"), 200), E["pie"])])]
    doc.build(h)
    return buf.getvalue()
