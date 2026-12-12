"""Views for the notes feature.

- :class:`NoteListView` — notes the current user may read, with filters.
- :class:`NoteCreateView` — the full create form (app or project scope).
- :class:`ProjectNoteCreateView` — the compact form on a project detail page.
- :class:`NoteUpdateView` — edit a note (author or staff only).
"""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import ListView

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_entity.models import Entity, EntityType
from farm.shortcuts import get_object_or_404

from .forms import NoteForm, ProjectNoteForm
from .models import Note, NoteScope


class NoteListView(LoginRequiredMixin, ListView):
    """List every note the signed-in user is allowed to read."""

    model = Note
    template_name = "app_note/note_list.html"
    context_object_name = "notes"
    paginate_by = 50

    def get_queryset(self):
        """Apply visibility, then the optional scope/project/text filters."""
        qs = (
            Note.objects.visible_to(self.request.user)
            .select_related("author", "project")
        )
        params = self.request.GET

        scope = params.get("scope")
        if scope in NoteScope.values:
            qs = qs.filter(scope=scope)

        project = params.get("project")
        if project and project.isdigit():
            qs = qs.filter(project_id=int(project))

        query = params.get("q")
        if query:
            qs = qs.filter(
                Q(title__icontains=query) | Q(body__icontains=query)
            )

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["filters"] = self.request.GET
        context["scope_choices"] = NoteScope.choices
        context["projects"] = Entity.objects.filter(
            entity_type=EntityType.PROJECT
        ).order_by("name")
        params = self.request.GET.copy()
        params.pop("page", None)
        context["querystring"] = params.urlencode()
        return context


class NoteCreateView(LoginRequiredMixin, View):
    """Create a note from the central Notes page."""

    template_name = "app_note/note_form.html"

    def get(self, request, *args, **kwargs):
        """Render the form, preselecting a project from ``?project=<pk>``."""
        initial = {}
        project_pk = request.GET.get("project")
        if project_pk and project_pk.isdigit():
            project = Entity.objects.filter(
                pk=project_pk, entity_type=EntityType.PROJECT
            ).first()
            if project is not None:
                initial = {"scope": NoteScope.PROJECT, "project": project}
        form = NoteForm(initial=initial)
        return render(
            request,
            self.template_name,
            {"form": form, "is_edit": False},
        )

    def post(self, request, *args, **kwargs):
        """Validate and save the note, always owned by the current user."""
        form = NoteForm(request.POST)
        if form.is_valid():
            note = form.save(commit=False)
            note.author = request.user
            note.save()
            logger.info(
                f"Note created | pk={note.pk} | user={request.user.username} | "
                f"scope={note.scope} | visibility={note.visibility}"
            )
            messages.success(request, _("Note saved."))
            if note.scope == NoteScope.PROJECT and note.project_id:
                return redirect("entity_detail", pk=note.project_id)
            return redirect("note_list")
        return render(
            request,
            self.template_name,
            {"form": form, "is_edit": False},
        )


class ProjectNoteCreateView(LoginRequiredMixin, View):
    """Create a project-scoped note from a project's detail page."""

    def get(self, request, *args, **kwargs):
        return redirect("entity_detail", pk=kwargs["pk"])

    def post(self, request, *args, **kwargs):
        project = get_object_or_404(
            Entity,
            pk=kwargs["pk"],
            error_message=_("Project not found or has been deleted."),
        )
        if project.entity_type != EntityType.PROJECT:
            raise Http404(_("This entity is not a project."))

        form = ProjectNoteForm(request.POST)
        if form.is_valid():
            note = form.save(commit=False)
            note.scope = NoteScope.PROJECT
            note.project = project
            note.author = request.user
            note.save()
            audit_logger.info(
                f"project_note_created | Note:{note.pk} | "
                f"user={request.user.username} | project={project.pk} | "
                f"visibility={note.visibility}"
            )
            messages.success(request, _("Note saved."))
        else:
            logger.warning(
                f"Project note rejected | project_pk={project.pk} | "
                f"user={request.user.username} | errors={form.errors.as_json()}"
            )
            messages.error(
                request, _("The note could not be saved. Title and note are required.")
            )
        return redirect("entity_detail", pk=project.pk)


class NoteUpdateView(LoginRequiredMixin, View):
    """Edit a note. Only its author or a staff user may open it."""

    template_name = "app_note/note_form.html"

    def _get_note(self, pk):
        note = get_object_or_404(
            Note,
            pk=pk,
            error_message=_("Note not found or has been deleted."),
        )
        if not (self.request.user == note.author or self.request.user.is_staff):
            # 404 rather than 403 so a private note's existence stays hidden.
            raise Http404(_("Note not found."))
        return note

    def get(self, request, *args, **kwargs):
        note = self._get_note(kwargs["pk"])
        form = NoteForm(instance=note)
        return render(
            request,
            self.template_name,
            {"form": form, "note": note, "is_edit": True},
        )

    def post(self, request, *args, **kwargs):
        note = self._get_note(kwargs["pk"])
        form = NoteForm(request.POST, instance=note)
        if form.is_valid():
            note = form.save()
            logger.info(
                f"Note updated | pk={note.pk} | user={request.user.username} | "
                f"scope={note.scope} | visibility={note.visibility}"
            )
            messages.success(request, _("Note updated."))
            return redirect("note_list")
        return render(
            request,
            self.template_name,
            {"form": form, "note": note, "is_edit": True},
        )
