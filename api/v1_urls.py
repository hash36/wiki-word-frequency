from django.urls import path

from .views import health, keywords, word_frequency

urlpatterns = [
    path("health/", health, name="v1-health"),
    path("word-frequency/", word_frequency, name="v1-word-frequency"),
    path("keywords/", keywords, name="v1-keywords"),
]
