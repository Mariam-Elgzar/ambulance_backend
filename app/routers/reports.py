from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import func
from datetime import datetime, timedelta
from io import BytesIO

from ..email_utils import send_report_email
from ..config import settings

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

from openpyxl import Workbook
import os
from ..pdf_helpers import ar

from ..database import get_db
from .. import models, auth

router = APIRouter(prefix="/reports", tags=["Reports"])


# ============================================================
# 1) summary
# ============================================================
@router.get("/summary")
def summary(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    total = db.query(func.count(models.AmbulanceEvent.id)).scalar()
    today = datetime.utcnow().date()
    today_count = db.query(func.count(models.AmbulanceEvent.id)).filter(
        func.date(models.AmbulanceEvent.timestamp) == today
    ).scalar()

    week_ago = datetime.utcnow() - timedelta(days=7)
    week_count = db.query(func.count(models.AmbulanceEvent.id)).filter(
        models.AmbulanceEvent.timestamp >= week_ago
    ).scalar()

    top_locations = db.query(
        models.AmbulanceEvent.location_name,
        func.count(models.AmbulanceEvent.id).label("count")
    ).filter(models.AmbulanceEvent.location_name.isnot(None)) \
     .group_by(models.AmbulanceEvent.location_name) \
     .order_by(func.count(models.AmbulanceEvent.id).desc()) \
     .limit(5).all()

    return {
        "total_events": total,
        "today": today_count,
        "last_7_days": week_count,
        "top_locations": [{"location": l, "count": c} for l, c in top_locations],
    }


# ============================================================
# 2) helper: get all events from DB
# ============================================================
def _get_all_events(db: Session):
    return db.query(models.AmbulanceEvent).order_by(
        models.AmbulanceEvent.timestamp.desc()
    ).all()


# ============================================================
# 3) Download PDF
# ============================================================
FONT_PATH = os.path.join(os.path.dirname(__file__),  "..", "..", "fonts", "Amiri-Regular.ttf")
FONT_NAME = "Amiri"
pdfmetrics.registerFont(TTFont(FONT_NAME, FONT_PATH))

def _build_pdf_bytes(events) -> bytes:
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4)
    elements = []

    # Styles بخط عربي
    title_style = ParagraphStyle(
        "TitleAr",
        fontName=FONT_NAME,
        fontSize=18,
        alignment=1,  # center
        spaceAfter=12,
    )
    normal_style = ParagraphStyle(
        "NormalAr",
        fontName=FONT_NAME,
        fontSize=11,
        alignment=2,  # right
        spaceAfter=8,
    )
    cell_style = ParagraphStyle(
        "CellAr",
        fontName=FONT_NAME,
        fontSize=9,
        alignment=1,  # center
    )

    # العنوان
    elements.append(Paragraph(ar("تقرير مرور سيارات الإسعاف"), title_style))
    elements.append(Spacer(1, 12))

    elements.append(Paragraph(
        ar(f"وقت التوليد: {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC"),
        normal_style
    ))
    elements.append(Paragraph(
        ar(f"إجمالي الأحداث: {len(events)}"),
        normal_style
    ))
    elements.append(Spacer(1, 12))

    if events:
        # الهيدر بالعربي
        data = [[
            ar("#"),
            ar("الوقت (UTC)"),
            ar("المكان"),
            ar("خط العرض"),
            ar("خط الطول"),
            ar("الثقة"),
        ]]

        for i, e in enumerate(events, start=1):
            data.append([
                str(i),
                e.timestamp.strftime("%Y-%m-%d %H:%M:%S") if e.timestamp else "-",
                Paragraph(ar(e.location_name or "-"), cell_style),
                f"{e.latitude:.4f}" if e.latitude is not None else "-",
                f"{e.longitude:.4f}" if e.longitude is not None else "-",
                f"{e.confidence:.2f}" if e.confidence is not None else "-",
            ])

        table = Table(data, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f4e79")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, -1), FONT_NAME),   # ← الخط العربي على كل الخلايا
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f2f2")]),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(table)
    else:
        elements.append(Paragraph(ar("لا توجد أحداث مسجلة حتى الآن."), normal_style))

    doc.build(elements)
    return buffer.getvalue()

@router.get("/download/pdf")
def download_pdf(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    events = _get_all_events(db)
    pdf_bytes = _build_pdf_bytes(events)
    filename = f"ambulance_report_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.pdf"
    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


# ============================================================
# 4) Download Excel
# ============================================================
@router.get("/download/excel")
def download_excel(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    events = _get_all_events(db)

    wb = Workbook()
    ws = wb.active
    ws.title = "Ambulance Events"

    # header
    headers = ["ID", "Timestamp (UTC)", "Location", "Latitude", "Longitude", "Confidence", "Image Path"]
    ws.append(headers)

    for e in events:
        ws.append([
            e.id,
            e.timestamp.strftime("%Y-%m-%d %H:%M:%S") if e.timestamp else "",
            e.location_name or "",
            e.latitude if e.latitude is not None else "",
            e.longitude if e.longitude is not None else "",
            e.confidence if e.confidence is not None else "",
            e.image_path or "",
        ])

    # handle header
    from openpyxl.styles import Font, PatternFill, Alignment
    header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    for cell in ws[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    # handle column width
    widths = [6, 22, 25, 12, 12, 12, 40]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + i)].width = w

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    filename = f"ambulance_report_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )

# ============================================================
# 5) send the report to admin by send email
# ============================================================
@router.post("/send-email")
def send_report_to_admin(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    # 1. جهّزي البيانات
    events = _get_all_events(db)
    total = len(events)

    from datetime import datetime as _dt
    today = _dt.utcnow().date()
    today_count = sum(1 for e in events if e.timestamp and e.timestamp.date() == today)

    # 2. ولّدي الـ PDF في الذاكرة
    pdf_bytes = _build_pdf_bytes(events)

    # 3. اسم الملف
    filename = f"ambulance_report_{_dt.utcnow().strftime('%Y%m%d_%H%M%S')}.pdf"

    # 4. إيميل الأدمن: من .env أو إيميل المستخدم الحالي
    to_email = settings.ADMIN_EMAIL or current_user.email

    # 5. ابعت
    try:
        send_report_email(
            to_email=to_email,
            pdf_bytes=pdf_bytes,
            filename=filename,
            total_events=total,
            events_today=today_count,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"فشل إرسال الإيميل: {e}")

    return {
        "message": "The report is sent",
        "to": to_email,
        "total_events": total,
        "events_today": today_count,
    }
