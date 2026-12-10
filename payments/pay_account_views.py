"""Car owners set where they get paid (payments.models.PayAccount):
- a FleetPartner's org-admin from the admin dashboard (their own organization only);
- a SilverLake platform superadmin for any FleetPartner or driver-partner (?organization=<id> or
  ?driver=<id>), e.g. on the owner's behalf;
- a driver-partner from the driver portal (their own only).

Changing where money goes is the most sensitive thing an owner can do, so every change is
audit-logged (field names and the new destination, never hidden) and only superadmin-tier
accounts can make one - an org's day-to-day support staff can see it but not change it."""
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_admin_action
from core.permissions import IsSupportStaff, get_user_organization
from drivers.models import Driver
from drivers.permissions import IsDriverUser
from fleet.models import FleetPartner

from .models import PayAccount, PayAccountKind
from .pay_accounts import clean_details, validate_details


def _payload(account, owner_type, owner):
    owner_name = owner.name if owner_type == 'organization' else owner.full_name
    base = {
        'owner_type': owner_type, 'owner_id': owner.pk, 'owner_name': owner_name,
        'kind_choices': [{'value': v, 'label': label} for v, label in PayAccountKind.choices],
    }
    if account is None:
        return {**base, 'exists': False, 'kind': '', 'paybill_number': '', 'account_number': '', 'bank_name': '',
                'till_number': '', 'phone_number': '', 'account_name': '', 'description': '', 'can_prompt': False,
                'updated_at': None, 'updated_by': None}
    return {
        **base, 'exists': True, 'kind': account.kind, 'paybill_number': account.paybill_number,
        'account_number': account.account_number, 'bank_name': account.bank_name,
        'till_number': account.till_number, 'phone_number': account.phone_number,
        'account_name': account.account_name, 'description': account.describe(), 'can_prompt': account.can_prompt,
        'updated_at': account.updated_at,
        'updated_by': (account.updated_by.get_full_name() or account.updated_by.email) if account.updated_by_id else None,
    }


def _save(request, owner_type, owner):
    kind = str(request.data.get('kind') or '').strip()
    errors = validate_details(kind, request.data)
    if errors:
        return Response(errors, status=status.HTTP_400_BAD_REQUEST)
    details = clean_details(kind, request.data)
    lookup = {owner_type: owner}
    account = PayAccount.objects.filter(**lookup).first() or PayAccount(**lookup)
    before = account.describe() if account.pk else 'none'
    account.kind = kind
    for field, value in details.items():
        setattr(account, field, value)
    account.updated_by = request.user
    account.save()
    log_admin_action(request, 'pay_account.update', owner, detail=f'{before} -> {account.describe()}')
    return Response(_payload(account, owner_type, owner))


class AdminPayAccountView(APIView):
    """GET for any staff in scope; PUT for superadmin-tier only (see module docstring)."""

    permission_classes = [IsSupportStaff]

    def _owner(self, request):
        organization = get_user_organization(request.user)
        if organization is not None:
            return 'organization', organization  # a partner's own staff only ever see their own
        if request.query_params.get('driver'):
            return 'driver', get_object_or_404(Driver, pk=request.query_params['driver'])
        if request.query_params.get('organization'):
            return 'organization', get_object_or_404(FleetPartner, pk=request.query_params['organization'])
        return None, None

    def get(self, request):
        owner_type, owner = self._owner(request)
        if owner is None:
            return Response({'detail': 'Choose a fleet partner or driver.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_payload(PayAccount.objects.filter(**{owner_type: owner}).first(), owner_type, owner))

    def put(self, request):
        if not request.user.is_superuser:
            return Response(
                {'detail': 'Only an admin can change where payments go.'}, status=status.HTTP_403_FORBIDDEN,
            )
        owner_type, owner = self._owner(request)
        if owner is None:
            return Response({'detail': 'Choose a fleet partner or driver.'}, status=status.HTTP_400_BAD_REQUEST)
        return _save(request, owner_type, owner)


class DriverPayAccountView(APIView):
    """A driver-partner's own pay account, from the driver portal."""

    permission_classes = [IsDriverUser]

    def get(self, request):
        driver = request.user.driver_profile
        return Response(_payload(PayAccount.objects.filter(driver=driver).first(), 'driver', driver))

    def put(self, request):
        return _save(request, 'driver', request.user.driver_profile)
