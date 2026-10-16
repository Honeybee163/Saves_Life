from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from ..models import Requester









@staff_member_required
# Allows an admin user to download the requester's uploaded proof document.
# It shows a 404 error if no document exists or the file is missing.
def download_requester_proof(request, requester_id):

    requester = get_object_or_404(Requester, id=requester_id)

    if not requester.proof_document:

        raise Http404('No proof document uploaded.')

    try:

        return FileResponse(

            requester.proof_document.open('rb'),

            as_attachment=request.GET.get('inline') != '1',

            filename=requester.proof_document.name.rsplit('/', 1)[-1],

        )

    except FileNotFoundError as exc:

        raise Http404('Proof file is not available on this server.') from exc

