from django.contrib import admin, messages
from django.shortcuts import get_object_or_404, redirect
from django.urls import path, reverse
from django.utils.html import format_html

from .models import BloodRequest, Doner, Requester, RequesterNeed
from .views.matching import (
    approval_blocker,
    approve_requester,
    cancel_donor_request,
    cancel_need,
    dispatch_need_to_matching_donors,
    reject_requester,
)


class AcceptedDonorInline(admin.TabularInline):
    model = BloodRequest
    extra = 0
    can_delete = False
    show_change_link = True
    fields = ('donor_name', 'blood_group', 'donor_phone', 'donor_email', 'status', 'responded_at')
    readonly_fields = fields
    verbose_name = 'Donor request'
    verbose_name_plural = 'Donor responses (accepted donors appear here as they accept)'

    def donor_name(self, obj):
        return obj.donor.name

    def blood_group(self, obj):
        return obj.donor.blood_grp

    def donor_phone(self, obj):
        return obj.donor.phone or '—'

    def donor_email(self, obj):
        return obj.donor.email


@admin.register(Doner)
class DonerAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'blood_grp',
        'city',
        'donor_availability',
        'unavailable_until',
        'cooldown_reminder_due_on',
        'last_donation_date',
        'availability_now',
        'email',
    )
    list_filter = (
        'blood_grp',
        'donor_availability',
        'city',
    )
    search_fields = (
        'name',
        'email',
        'approximate_location',
    )

    @admin.display(description='Available for new requests now')
    def availability_now(self, obj):
        reason = obj.unavailability_reason()
        return 'Yes' if reason is None else f'No - {reason}'


@admin.register(Requester)
class RequesterAdmin(admin.ModelAdmin):
    list_display = (
        'hospital_name',
        'requester_type',
        'email',
        'email_verified',
        'phone',
        'city',
        'proof_type',
        'verification_status',
        'created_at',
    )
    list_filter = (
        'verification_status',
        'requester_type',
        'email_verified',
        'proof_type',
        'city',
    )
    search_fields = (
        'hospital_name',
        'email',
        'phone',
        'city',
    )
    ordering = ('-created_at',)
    fieldsets = (
        ('Registration', {'fields': (
            'requester_type',
            'contact_name',
            'email',
            'email_verified',
            'email_verified_at',
            'phone',
            'hospital_name',
            'city',
            'created_at',
        )}),
        ('Verification', {'fields': (
            'verification_status',
            'proof_type',
            'proof_document',
            'proof_link',
            'verified_by',
            'verified_at',
            'rejected_by',
            'rejected_at',
            'rejection_reason',
        )}),
        ('Account', {'fields': ('password',), 'classes': ('collapse',)}),
        ('Older registrations only (no longer collected)', {
            'fields': (
                'required_blood_group',
                'required_units',
                'hospital_address',
                'date_and_time',
                'urgency',
                'patient_name',
                'request_status',
            ),
            'classes': ('collapse',),
        }),
    )
    # The status can only be changed with the Approve / Reject actions below,
    # so verified_by / rejected_by and the timestamps are always recorded.
    readonly_fields = (
        'created_at',
        'requester_type',
        'email_verified',
        'email_verified_at',
        'proof_document',
        'proof_link',
        'verified_at',
        'verified_by',
        'rejected_at',
        'rejected_by',
        'rejection_reason',
        'required_blood_group',
        'required_units',
        'hospital_address',
        'date_and_time',
        'urgency',
        'patient_name',
        'request_status',
    )
    change_form_template = 'admin/DONOR/requester/change_form.html'

    def proof_link(self, obj):
        if not obj.pk or not obj.proof_document:
            return 'No document uploaded.'
        url = reverse('admin_requester_proof', args=[obj.pk])
        return format_html('<a href="{}" target="_blank">View / download proof</a>', url)

    proof_link.short_description = 'Uploaded proof'

    def get_urls(self):
        urls = super().get_urls()
        extra = [
            path(
                '<int:requester_id>/verify/',
                self.admin_site.admin_view(self.verify_view),
                name='donor_requester_verify',
            ),
        ]
        return extra + urls

    def verify_view(self, request, requester_id):
        requester = get_object_or_404(Requester, id=requester_id)
        if request.method != 'POST':
            return redirect(
                reverse('admin:DONOR_requester_change', args=[requester_id])
            )

        action = request.POST.get('verification_action')
        if action == 'approve' and requester.is_approved:
            self.message_user(request, f'{requester.hospital_name} is already approved.', messages.INFO)
        elif action == 'approve' and approval_blocker(requester):
            self.message_user(request, approval_blocker(requester), messages.ERROR)
        elif action == 'approve':
            notified = approve_requester(requester, request.user)
            self.message_user(
                request,
                f'{requester.hospital_name} is now an approved requester and can create blood requests.'
                + (f' {notified} matching donor(s) were notified for an existing open request.' if notified else ''),
                messages.SUCCESS,
            )
        elif action == 'reject':
            reason = (request.POST.get('rejection_reason') or '').strip()
            if not reason:
                self.message_user(
                    request,
                    'A rejection reason is required.',
                    messages.ERROR,
                )
            else:
                reject_requester(requester, request.user, reason)
                self.message_user(
                    request,
                    f'{requester.hospital_name} was rejected.',
                    messages.WARNING,
                )
        return redirect(reverse('admin:DONOR_requester_change', args=[requester_id]))


@admin.register(RequesterNeed)
class RequesterNeedAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'requester',
        'required_blood_group',
        'required_units',
        'status',
        'created_at',
        'expires_at',
    )
    list_filter = ('status', 'required_blood_group', 'urgency')
    search_fields = ('requester__hospital_name', 'patient_name')
    readonly_fields = ('created_at', 'cancelled_at', 'completed_at', 'expires_at', 'expired_at')
    inlines = [AcceptedDonorInline]
    actions = ['cancel_blood_requests']

    @admin.action(description='Cancel selected blood requests (releases accepted donors)')
    def cancel_blood_requests(self, request, queryset):
        cancelled = sum(1 for need in queryset if cancel_need(need, 'admin'))
        self.message_user(request, f'Cancelled {cancelled} blood request(s).')

    def save_model(self, request, obj, form, change):
        is_new = obj.pk is None
        super().save_model(request, obj, form, change)
        if is_new and obj.requester.is_approved:
            created = dispatch_need_to_matching_donors(obj)
            if created:
                self.message_user(
                    request,
                    f'Blood request successfully sent to {created} available '
                    f'{obj.required_blood_group} donor(s).',
                    messages.SUCCESS,
                )
            else:
                self.message_user(
                    request,
                    'No available donors found for this blood group.',
                    messages.WARNING,
                )


@admin.register(BloodRequest)
class BloodRequestAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'donor',
        'requester',
        'need',
        'status',
        'created_at',
        'responded_at',
    )
    list_filter = ('status', 'need', 'donor__blood_grp')
    search_fields = (
        'donor__name',
        'donor__email',
        'donor__phone',
        'requester__hospital_name',
        'requester__patient_name',
    )
    actions = ['cancel_without_donation']
    change_form_template = 'admin/DONOR/bloodrequest/change_form.html'
    # Status changes only through the real workflow (donor / requester); an
    # admin must not be able to mark a donation as done by editing this field.
    readonly_fields = (
        'status',
        'created_at',
        'responded_at',
        'accepted_at',
        'cancelled_at',
        'cancelled_by',
        'completed_at',
        'donation_date',
    )

    @admin.action(description='Cancel selected requests without recording a donation')
    def cancel_without_donation(self, request, queryset):
        updated = sum(
            1 for blood_request in queryset.select_related('need')
            if cancel_donor_request(blood_request, 'admin')
        )
        self.message_user(request, f'Cancelled {updated} request(s). No cooldown applied.')
