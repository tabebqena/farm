"""URL routing for the notes app."""

from django.urls import path

from . import views

urlpatterns = [
    path("", views.NoteListView.as_view(), name="note_list"),
    path("add/", views.NoteCreateView.as_view(), name="note_create"),
    path(
        "project/<int:pk>/add/",
        views.ProjectNoteCreateView.as_view(),
        name="project_note_create",
    ),
    path("<int:pk>/edit/", views.NoteUpdateView.as_view(), name="note_edit"),
]
