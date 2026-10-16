"""
Donor history page, achievement badges and the donation certificate (PDF).

Everything shown here is derived from BloodRequest rows, so it can never get
out of sync with what the requesters actually confirmed:
  * "accepted"  = the donor said yes (accepted_at is set),
  * "donated"   = the requester confirmed the donation (status Completed).
"""
from io import BytesIO

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from ..models import BloodRequest, Doner

# One confirmed donation counts as one life saved. (A single donation can help
# more than one patient, but we only claim what we can stand behind.)
LIVES_PER_DONATION = 1

DONATION_BADGES = (
    (1, "First drop", "Your very first confirmed donation."),
    (3, "3 lives saved", "Three confirmed donations."),
    (5, "5 lives saved", "Five confirmed donations."),
    (10, "10 lives saved", "Ten confirmed donations - a true hero."),
    (25, "25 lives saved", "Twenty-five confirmed donations - a legend."),
)
RESPONDER_BADGE = (5, "Always ready", "Accepted five or more blood requests.")


def certificate_number(blood_request):
    year = (blood_request.donation_date or timezone.localdate()).year
    return f"BC-{year}-{blood_request.pk:06d}"


def build_badges(donations, accepted):
    lives = donations * LIVES_PER_DONATION
    badges = []
    for threshold, name, description in DONATION_BADGES:
        badges.append(
            {
                "name": name,
                "description": description,
                "earned": lives >= threshold,
                "progress": min(lives, threshold),
                "target": threshold,
            }
        )
    threshold, name, description = RESPONDER_BADGE
    badges.append(
        {
            "name": name,
            "description": description,
            "earned": accepted >= threshold,
            "progress": min(accepted, threshold),
            "target": threshold,
        }
    )
    return badges


def donor_history_data(donor):
    requests = BloodRequest.objects.filter(donor=donor)
    donations = list(
        requests.filter(status="Completed")
        .select_related("requester", "need")
        .order_by("-donation_date", "-completed_at")
    )
    for item in donations:
        item.certificate_no = certificate_number(item)

    accepted = requests.filter(accepted_at__isnull=False).count()
    received = requests.count()
    badges = build_badges(len(donations), accepted)
    earned = [b for b in badges if b["earned"]]
    upcoming = next((b for b in badges if not b["earned"]), None)

    return {
        "donations": donations,
        "donation_count": len(donations),
        "lives_saved": len(donations) * LIVES_PER_DONATION,
        "accepted_count": accepted,
        "received_count": received,
        "badges": badges,
        "earned_count": len(earned),
        "next_badge": upcoming,
    }


def donor_history(request):
    donor_id = request.session.get("donor_id")
    if not donor_id:
        messages.info(request, "Please log in as a donor to see your history.")
        return redirect("login")

    donor = get_object_or_404(Doner, id=donor_id)
    context = donor_history_data(donor)
    context.update(
        {
            "donor": donor,
            "unavailability_reason": donor.unavailability_reason(),
            "next_available": (
                donor.unavailable_until
                if donor.unavailable_until and donor.unavailable_until > timezone.localdate()
                else None
            ),
        }
    )
    return render(request, "donor_history.html", context)


# ---------------------------------------------------------------------------
# Certificate
# ---------------------------------------------------------------------------
def render_certificate_pdf(blood_request):
    """Build the certificate for one confirmed donation and return PDF bytes."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas

    donor = blood_request.donor
    hospital = blood_request.requester.hospital_name
    city = blood_request.requester.city
    when = blood_request.donation_date
    blood_group = donor.blood_grp

    red = colors.HexColor("#b3132b")
    ink = colors.HexColor("#231f20")
    muted = colors.HexColor("#746d70")

    width, height = landscape(A4)
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width, height))
    pdf.setTitle(f"Blood donation certificate - {donor.name}")
    pdf.setAuthor("Blood Connect")

    # Double border
    pdf.setStrokeColor(red)
    pdf.setLineWidth(5)
    pdf.rect(22, 22, width - 44, height - 44)
    pdf.setLineWidth(1)
    pdf.rect(34, 34, width - 68, height - 68)

    # Blood-drop emblem
    cx, cy = width / 2, height - 105
    drop = pdf.beginPath()
    drop.moveTo(cx, cy + 34)
    drop.curveTo(cx + 8, cy + 18, cx + 26, cy + 4, cx + 26, cy - 12)
    drop.curveTo(cx + 26, cy - 28, cx + 14, cy - 38, cx, cy - 38)
    drop.curveTo(cx - 14, cy - 38, cx - 26, cy - 28, cx - 26, cy - 12)
    drop.curveTo(cx - 26, cy + 4, cx - 8, cy + 18, cx, cy + 34)
    pdf.setFillColor(red)
    pdf.setStrokeColor(red)
    pdf.drawPath(drop, fill=1, stroke=0)

    pdf.setFillColor(red)
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawCentredString(width / 2, height - 165, "B L O O D   C O N N E C T")

    pdf.setFillColor(ink)
    pdf.setFont("Times-Bold", 38)
    pdf.drawCentredString(width / 2, height - 215, "Certificate of Appreciation")

    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 14)
    pdf.drawCentredString(width / 2, height - 255, "This certificate is proudly presented to")

    # Donor name, shrunk to fit long names
    name = donor.name.strip()
    size = 36
    pdf.setFont("Times-BoldItalic", size)
    while pdf.stringWidth(name, "Times-BoldItalic", size) > width - 160 and size > 16:
        size -= 2
    pdf.setFillColor(red)
    pdf.setFont("Times-BoldItalic", size)
    pdf.drawCentredString(width / 2, height - 305, name)
    pdf.setStrokeColor(muted)
    pdf.setLineWidth(0.6)
    pdf.line(width / 2 - 200, height - 316, width / 2 + 200, height - 316)

    pdf.setFillColor(ink)
    pdf.setFont("Helvetica", 14)
    pdf.drawCentredString(
        width / 2,
        height - 348,
        f"for donating blood (group {blood_group}) on {when:%d %B %Y}",
    )
    pdf.drawCentredString(
        width / 2,
        height - 370,
        f"at the request of {hospital}, {city}.",
    )
    pdf.setFont("Helvetica-Oblique", 13)
    pdf.setFillColor(muted)
    pdf.drawCentredString(
        width / 2,
        height - 405,
        "Your generosity gave someone the chance to go home to their family. Thank you.",
    )

    # Footer
    pdf.setFont("Helvetica", 10)
    pdf.setFillColor(muted)
    pdf.drawString(70, 62, f"Certificate no. {certificate_number(blood_request)}")
    pdf.drawRightString(width - 70, 62, f"Issued {timezone.localdate():%d %B %Y}")
    pdf.drawCentredString(
        width / 2, 62, "Donation confirmed by the requester on Blood Connect"
    )

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def donor_certificate(request, request_id):
    donor_id = request.session.get("donor_id")
    if not donor_id:
        messages.info(request, "Please log in as a donor to download your certificate.")
        return redirect("login")

    # Only the donor's own, requester-confirmed donations have a certificate.
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related("donor", "requester"),
        id=request_id,
        donor_id=donor_id,
    )
    if blood_request.status != "Completed" or not blood_request.donation_date:
        raise Http404("No certificate for this request.")

    pdf = render_certificate_pdf(blood_request)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="blood-donation-certificate-{certificate_number(blood_request)}.pdf"'
    )
    response["Cache-Control"] = "private, no-store"
    return response
