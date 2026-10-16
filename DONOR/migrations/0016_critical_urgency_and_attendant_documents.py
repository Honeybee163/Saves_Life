from django.db import migrations, models


def emergency_to_critical(apps, schema_editor):
    """'Emergency' is now called 'Critical'. Keep every existing request."""
    for model_name in ("Requester", "RequesterNeed"):
        apps.get_model("DONOR", model_name).objects.filter(
            urgency="Emergency"
        ).update(urgency="Critical")


def critical_to_emergency(apps, schema_editor):
    for model_name in ("Requester", "RequesterNeed"):
        apps.get_model("DONOR", model_name).objects.filter(
            urgency="Critical"
        ).update(urgency="Emergency")


class Migration(migrations.Migration):

    dependencies = [
        ('DONOR', '0015_requester_types_otp_expiry_reminders'),
    ]

    operations = [
        migrations.AlterField(
            model_name='requester',
            name='proof_type',
            field=models.CharField(blank=True, choices=[('employee_id', 'Work / Employee ID'), ('driving_license', 'Driving License'), ('cnic', 'CNIC / National ID'), ('hospital_license', 'Hospital / Blood bank license'), ('ngo_registration', 'NGO registration certificate'), ('other', 'Other accepted document'), ('hospital_admission', 'Hospital admission slip / patient file'), ('doctor_blood_slip', "Doctor's blood requirement slip"), ('hospital_letter', 'Hospital / blood bank request letter')], max_length=30),
        ),
        migrations.AlterField(
            model_name='requester',
            name='urgency',
            field=models.CharField(choices=[('Normal', 'Normal'), ('Urgent', 'Urgent'), ('Critical', 'Critical')], default='Normal', max_length=10),
        ),
        migrations.AlterField(
            model_name='requesterneed',
            name='urgency',
            field=models.CharField(choices=[('Normal', 'Normal'), ('Urgent', 'Urgent'), ('Critical', 'Critical')], default='Normal', max_length=10),
        ),
        migrations.RunPython(emergency_to_critical, critical_to_emergency),
    ]
