from django.urls import path
from . import views

app_name = "interviews"

urlpatterns = [
    path("", views.index, name="index"),
    path("new/", views.create, name="create"),
    path("<uuid:pk>/", views.session_detail, name="session"),
    path("<uuid:pk>/answer/<int:position>/", views.submit_answer, name="submit_answer"),
    path("<uuid:pk>/delete/", views.delete, name="delete"),
]
