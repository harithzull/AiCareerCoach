from django.urls import path
from . import views

app_name = "recommender"

urlpatterns = [
    path('history/', views.history, name='history'),
    path('explore/', views.explore, name='explore'),
    path('compare/', views.compare, name='compare'),
    path('career/<int:career_id>/', views.career_detail, name='career_detail'),
    path('career/<int:career_id>/bookmark/', views.toggle_bookmark, name='toggle_bookmark'),
    path("", views.results, name="results"),
]
