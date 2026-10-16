from django.db import migrations, models
import django.db.models.deletion


def copy_existing_needs(apps, schema_editor):
    Requester = apps.get_model('DONOR', 'Requester')
    RequesterNeed = apps.get_model('DONOR', 'RequesterNeed')
    BloodRequest = apps.get_model('DONOR', 'BloodRequest')
    for requester in Requester.objects.all():
        need = RequesterNeed.objects.create(
            requester_id=requester.id,
            required_blood_group=requester.required_blood_group,
            required_units=requester.required_units,
            date_and_time=requester.date_and_time,
            urgency=requester.urgency,
            patient_name=requester.patient_name,
            status=requester.request_status,
        )
        BloodRequest.objects.filter(requester_id=requester.id, need__isnull=True).update(need_id=need.id)


def reverse_copy(apps, schema_editor):
    RequesterNeed = apps.get_model('DONOR', 'RequesterNeed')
    RequesterNeed.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [('DONOR', '0006_alter_doner_email_or_phone')]
    operations = [
        migrations.CreateModel(
            name='RequesterNeed',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('required_blood_group', models.CharField(choices=[('A+', 'A+'), ('A-', 'A-'), ('B+', 'B+'), ('B-', 'B-'), ('AB+', 'AB+'), ('AB-', 'AB-'), ('O+', 'O+'), ('O-', 'O-')], max_length=5)),
                ('required_units', models.PositiveIntegerField(default=1)),
                ('date_and_time', models.DateTimeField()),
                ('urgency', models.CharField(choices=[('Normal', 'Normal'), ('Urgent', 'Urgent'), ('Emergency', 'Emergency')], default='Normal', max_length=10)),
                ('patient_name', models.CharField(blank=True, max_length=100, null=True)),
                ('status', models.CharField(choices=[('Open', 'Open'), ('Donor contacted', 'Donor contacted'), ('Donor accepted', 'Donor accepted'), ('Fulfilled', 'Fulfilled'), ('Cancelled', 'Cancelled'), ('Expired', 'Expired')], default='Open', max_length=20)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('requester', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='needs', to='DONOR.requester')),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.AddField(
            model_name='bloodrequest', name='need',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='donor_requests', to='DONOR.requesterneed'),
        ),
        migrations.RunPython(copy_existing_needs, reverse_copy),
    ]
