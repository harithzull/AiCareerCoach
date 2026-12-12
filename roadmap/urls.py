from django.urls import path
from . import views

app_name = "roadmap"

urlpatterns = [
    path("", views.index, name="index"),
    path("<int:career_id>/", views.roadmap, name="roadmap"),
    path("<int:career_id>/regenerate/", views.regenerate, name="regenerate"),
    path("<int:career_id>/step/<int:step_index>/", views.update_step, name="update_step"),
]
