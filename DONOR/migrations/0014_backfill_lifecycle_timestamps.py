from django.db import migrations
from django.db.models import F


def backfill(apps, schema_editor):
    """Fill the new audit columns from data the old schema already had."""
    Requester = apps.get_model('DONOR', 'Requester')
    BloodRequest = apps.get_model('DONOR', 'BloodRequest')
    RequesterNeed = apps.get_model('DONOR', 'RequesterNeed')

    # Rejections used to be stored in verified_by / verified_at. Move them to
    # the dedicated rejected_* columns so "who approved" and "who rejected"
    # are no longer mixed up.
    Requester.objects.filter(verification_status='Rejected', rejected_at__isnull=True).update(
        rejected_at=F('verified_at'),
        rejected_by=F('verified_by'),
        verified_at=None,
        verified_by=None,
    )

    # responded_at was the only timestamp for accept / cancel / completion.
    BloodRequest.objects.filter(status__in=['Accepted', 'Completed'], accepted_at__isnull=True).update(
        accepted_at=F('responded_at')
    )
    BloodRequest.objects.filter(status='Cancelled', cancelled_at__isnull=True).update(
        cancelled_at=F('responded_at')
    )
    BloodRequest.objects.filter(status='Completed', completed_at__isnull=True).update(
        completed_at=F('responded_at')
    )

    # Completed donations: use the donor's recorded last donation date when it
    # is available, so the history shows the actual donation date.
    for blood_request in BloodRequest.objects.filter(status='Completed', donation_date__isnull=True).select_related('donor'):
        if blood_request.donor.last_donation_date:
            blood_request.donation_date = blood_request.donor.last_donation_date
            blood_request.save(update_fields=['donation_date'])

    RequesterNeed.objects.filter(status='Fulfilled', completed_at__isnull=True).update(
        completed_at=F('created_at')
    )


class Migration(migrations.Migration):

    dependencies = [
        ('DONOR', '0013_requester_verification_and_donor_request_lifecycle'),
    ]

    operations = [
        # Not reversible on purpose: the old columns still hold nothing we need to restore.
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
