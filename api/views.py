import logging
import time

from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .observability import log_event, truncate
from .wordfreq import (
    ArticleNotFoundError,
    WikipediaFetchError,
    keywords_dictionary,
    word_frequency_dictionary,
)

logger = logging.getLogger(__name__)

MAX_DEPTH = 5
DEFAULT_MAX_ARTICLES = 200
MAX_MAX_ARTICLES = 500


@api_view(["GET"])
def health(_request):
    return Response({"status": "ok"})


class WordFrequencyQuerySerializer(serializers.Serializer):
    article = serializers.CharField(allow_blank=False, trim_whitespace=True)
    depth = serializers.IntegerField(min_value=0, max_value=MAX_DEPTH)
    max_articles = serializers.IntegerField(
        min_value=1,
        max_value=MAX_MAX_ARTICLES,
        required=False,
        default=DEFAULT_MAX_ARTICLES,
    )

    def validate_depth(self, value: int) -> int:
        if isinstance(self.initial_data.get("depth"), bool):
            raise serializers.ValidationError("A valid integer is required.")
        return value

    def validate_max_articles(self, value: int) -> int:
        if isinstance(self.initial_data.get("max_articles"), bool):
            raise serializers.ValidationError("A valid integer is required.")
        return value


class KeywordsBodySerializer(serializers.Serializer):
    article = serializers.CharField(allow_blank=False, trim_whitespace=True)
    depth = serializers.IntegerField(min_value=0, max_value=MAX_DEPTH)
    ignore_list = serializers.ListField(child=serializers.CharField(), allow_empty=True)
    percentile = serializers.IntegerField(min_value=0, max_value=100)
    max_articles = serializers.IntegerField(
        min_value=1,
        max_value=MAX_MAX_ARTICLES,
        required=False,
        default=DEFAULT_MAX_ARTICLES,
    )

    def validate_depth(self, value: int) -> int:
        if isinstance(self.initial_data.get("depth"), bool):
            raise serializers.ValidationError("A valid integer is required.")
        return value

    def validate_percentile(self, value: int) -> int:
        if isinstance(self.initial_data.get("percentile"), bool):
            raise serializers.ValidationError("A valid integer is required.")
        return value

    def validate_max_articles(self, value: int) -> int:
        if isinstance(self.initial_data.get("max_articles"), bool):
            raise serializers.ValidationError("A valid integer is required.")
        return value

    def validate_ignore_list(self, value: list[str]) -> list[str]:
        raw = self.initial_data.get("ignore_list")
        if not isinstance(raw, list):
            raise serializers.ValidationError("Expected a list of strings.")
        if any(not isinstance(item, str) for item in raw):
            raise serializers.ValidationError("Expected a list of strings.")
        return value


def _serializer_errors_to_simple_dict(errors: dict) -> dict[str, str]:
    simplified: dict[str, str] = {}
    for field, messages in errors.items():
        if isinstance(messages, (list, tuple)) and messages:
            simplified[str(field)] = str(messages[0])
        else:
            simplified[str(field)] = str(messages)
    return simplified


def _error_envelope(*, code: str, message: str, details: dict | None = None) -> dict:
    payload: dict = {
        "error": {
            "code": str(code),
            "message": str(message),
        }
    }
    if details is not None:
        payload["error"]["details"] = details
    return payload


class WordFrequencyView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        started = time.perf_counter()
        serializer = WordFrequencyQuerySerializer(data=request.query_params)
        if not serializer.is_valid():
            log_event(
                logger,
                level=logging.INFO,
                event="api.word_frequency.validation_error",
                method=request.method,
                path=request.path,
                errors=list(serializer.errors.keys()),
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            return Response(
                _error_envelope(
                    code="validation_error",
                    message="Invalid request parameters.",
                    details=_serializer_errors_to_simple_dict(serializer.errors),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        article = serializer.validated_data["article"]
        depth = serializer.validated_data["depth"]
        max_articles = serializer.validated_data["max_articles"]
        try:
            result = word_frequency_dictionary(article, depth, max_articles=max_articles)
        except ArticleNotFoundError:
            log_event(
                logger,
                level=logging.INFO,
                event="api.word_frequency.not_found",
                method=request.method,
                path=request.path,
                article=truncate(article),
                depth=depth,
                max_articles=max_articles,
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            return Response(
                _error_envelope(code="article_not_found", message="Article not found."),
                status=status.HTTP_404_NOT_FOUND,
            )
        except WikipediaFetchError:
            log_event(
                logger,
                level=logging.WARNING,
                event="api.word_frequency.upstream_error",
                method=request.method,
                path=request.path,
                article=truncate(article),
                depth=depth,
                max_articles=max_articles,
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            return Response(
                _error_envelope(
                    code="upstream_error",
                    message="Failed to fetch Wikipedia content.",
                ),
                status=status.HTTP_502_BAD_GATEWAY,
            )

        log_event(
            logger,
            level=logging.INFO,
            event="api.word_frequency.ok",
            method=request.method,
            path=request.path,
            article=truncate(article),
            depth=depth,
            max_articles=max_articles,
            unique_words=len(result),
            elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )
        return Response(result, status=status.HTTP_200_OK)


class KeywordsView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    def post(self, request):
        started = time.perf_counter()
        serializer = KeywordsBodySerializer(data=request.data)
        if not serializer.is_valid():
            log_event(
                logger,
                level=logging.INFO,
                event="api.keywords.validation_error",
                method=request.method,
                path=request.path,
                errors=list(serializer.errors.keys()),
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            return Response(
                _error_envelope(
                    code="validation_error",
                    message="Invalid request body.",
                    details=_serializer_errors_to_simple_dict(serializer.errors),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        article = serializer.validated_data["article"]
        depth = serializer.validated_data["depth"]
        ignore_list = serializer.validated_data["ignore_list"]
        percentile = serializer.validated_data["percentile"]
        max_articles = serializer.validated_data["max_articles"]
        try:
            result = keywords_dictionary(
                article,
                depth,
                ignore_list,
                percentile,
                max_articles=max_articles,
            )
        except ArticleNotFoundError:
            log_event(
                logger,
                level=logging.INFO,
                event="api.keywords.not_found",
                method=request.method,
                path=request.path,
                article=truncate(article),
                depth=depth,
                max_articles=max_articles,
                percentile=percentile,
                ignore_list_len=len(ignore_list),
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            return Response(
                _error_envelope(code="article_not_found", message="Article not found."),
                status=status.HTTP_404_NOT_FOUND,
            )
        except WikipediaFetchError:
            log_event(
                logger,
                level=logging.WARNING,
                event="api.keywords.upstream_error",
                method=request.method,
                path=request.path,
                article=truncate(article),
                depth=depth,
                max_articles=max_articles,
                percentile=percentile,
                ignore_list_len=len(ignore_list),
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
            )
            return Response(
                _error_envelope(
                    code="upstream_error",
                    message="Failed to fetch Wikipedia content.",
                ),
                status=status.HTTP_502_BAD_GATEWAY,
            )

        log_event(
            logger,
            level=logging.INFO,
            event="api.keywords.ok",
            method=request.method,
            path=request.path,
            article=truncate(article),
            depth=depth,
            max_articles=max_articles,
            percentile=percentile,
            ignore_list_len=len(ignore_list),
            unique_words=len(result),
            elapsed_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )
        return Response(result, status=status.HTTP_200_OK)


word_frequency = WordFrequencyView.as_view()
keywords = KeywordsView.as_view()
