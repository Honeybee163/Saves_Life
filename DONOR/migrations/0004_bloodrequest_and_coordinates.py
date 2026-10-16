from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('DONOR', '0003_requester'),
    ]

    operations = [
        migrations.AddField(
            model_name='doner',
            name='latitude',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='doner',
            name='longitude',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='doner',
            name='approximate_location',
            field=models.CharField(max_length=200),
        ),
        migrations.AlterField(
            model_name='doner',
            name='donor_availability',
            field=models.CharField(
                choices=[
                    ('Available', 'Available'),
                    ('Temporarily unavailable', 'Temporarily unavailable'),
                    ('Not accepting requests', 'Not accepting requests'),
                ],
                default='Available',
                max_length=50,
            ),
        ),
        migrations.AddField(
            model_name='requester',
            name='latitude',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='requester',
            name='longitude',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='requester',
            name='hospital_address',
            field=models.CharField(max_length=200),
        ),
        migrations.AlterField(
            model_name='requester',
            name='required_units',
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AlterField(
            model_name='requester',
            name='request_status',
            field=models.CharField(
                choices=[
                    ('Open', 'Open'),
                    ('Donor contacted', 'Donor contacted'),
                    ('Donor accepted', 'Donor accepted'),
                    ('Fulfilled', 'Fulfilled'),
                    ('Cancelled', 'Cancelled'),
                    ('Expired', 'Expired'),
                ],
                default='Open',
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name='BloodRequest',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID'
                    )
                ),
                ('message', models.TextField(blank=True)),
                (
                    'status',
                    models.CharField(
                        choices=[
                            ('Pending', 'Pending'),
                            ('Accepted', 'Accepted'),
                            ('Rejected', 'Rejected'),
                            ('Cancelled', 'Cancelled'),
                        ],
                        default='Pending',
                        max_length=20,
                    )
                ),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('responded_at', models.DateTimeField(blank=True, null=True)),
                (
                    'donor',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='blood_requests',
                        to='DONOR.doner',
                    )
                ),
                (
                    'requester',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='blood_requests',
                        to='DONOR.requester',
                    )
                ),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
    ]
