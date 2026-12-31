from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.auth.models import Permission
from django.test import override_settings
from documents.models import Document
from paperless_ai.chat import CHAT_ERROR_MESSAGE, stream_chat_with_documents
from paperless_ai.client import AIClient
from rest_framework import status
from rest_framework.test import APITestCase

from paperless_personal_ai.models import PersonalAIProfile
from paperless_personal_ai.runtime import (
    GENERATION_UNAVAILABLE,
    PersonalAIGenerationError,
    generate_personal_metadata_suggestions,
    stream_personal_document_chat,
)
from paperless_personal_ai.service import (
    resolve_personal_llm_config,
    update_personal_ai_profile,
)
from paperless_personal_ai.tests.base import PersonalAIKeyFileMixin


async def async_chunks(*chunks):
    for chunk in chunks:
        yield chunk


def collect(chunks) -> list:
    """Drain an async stream from sync test code, on the test's own thread."""

    async def drain() -> list:
        return [chunk async for chunk in chunks]

    return async_to_sync(drain)()


@override_settings(AI_ENABLED=True)
class TestPersonalAIRuntimeBoundary(PersonalAIKeyFileMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = self.mapped_user("read-only-user")
        self.user.user_permissions.add(
            Permission.objects.get(codename="view_document"),
        )
        self.document = Document.objects.create(
            title="Allowed document",
            content="Allowed document body",
            checksum="personal-ai-allowed",
            mime_type="application/pdf",
            owner=self.user,
        )
        self.client.force_authenticate(self.user)

    def test_native_client_has_no_global_configuration_fallback(self):
        with self.assertRaises(TypeError):
            AIClient()

    @override_settings(LLM_EXTRA_PARAMS={"user": "administrator-passthrough"})
    def test_personal_client_ignores_global_passthrough_parameters(self):
        update_personal_ai_profile(
            self.user,
            api_key="personal-key",
            metadata_suggestions_enabled=True,
        )
        config = resolve_personal_llm_config(
            self.user.pk,
            "metadata_suggestions",
        )

        client = AIClient(config)

        self.assertEqual(config.llm_extra_params, {})
        self.assertNotIn("user", client.llm.additional_kwargs)

    @patch("paperless_personal_ai.runtime.get_ai_document_classification")
    def test_provider_exception_cannot_leak_credential(self, classify):
        secret = "provider-exception-secret"
        update_personal_ai_profile(
            self.user,
            api_key=secret,
            metadata_suggestions_enabled=True,
        )
        classify.side_effect = RuntimeError(f"Authorization: Bearer {secret}")
        config = resolve_personal_llm_config(
            self.user.pk,
            "metadata_suggestions",
        )

        with self.assertLogs("paperless_personal_ai.runtime", "WARNING") as logs:
            with self.assertRaisesRegex(
                PersonalAIGenerationError,
                GENERATION_UNAVAILABLE,
            ) as raised:
                generate_personal_metadata_suggestions(
                    document=self.document,
                    user=self.user,
                    client_config=config,
                    output_language="English",
                )

        self.assertNotIn(secret, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn(secret, "\n".join(logs.output))

    @patch("documents.views.generate_personal_metadata_suggestions")
    def test_read_only_owner_may_generate_but_not_apply_suggestions(self, generate):
        update_personal_ai_profile(
            self.user,
            api_key="suggestion-secret",
            metadata_suggestions_enabled=True,
        )
        no_choice = {"existing_ids": [], "new_names": []}
        generate.return_value = {
            "title": "Suggested title",
            "tags": no_choice,
            "correspondents": no_choice,
            "document_types": no_choice,
            "storage_paths": no_choice,
            "dates": [],
        }

        response = self.client.get(
            f"/api/documents/{self.document.pk}/ai_suggestions/",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Suggested title")
        self.assertFalse(self.user.has_perm("documents.change_document"))

    @patch("documents.views.stream_personal_document_chat")
    def test_chat_rejects_unrelated_document_before_streaming(self, stream_chat):
        update_personal_ai_profile(
            self.user,
            api_key="chat-secret",
            document_chat_enabled=True,
        )
        other = self.mapped_user("private-owner")
        private_document = Document.objects.create(
            title="Private document",
            content="Private body",
            checksum="personal-ai-private",
            mime_type="application/pdf",
            owner=other,
        )

        response = self.client.post(
            "/api/documents/chat/",
            {"q": "Tell me", "document_id": private_document.pk},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        stream_chat.assert_not_called()

    @patch("paperless_personal_ai.runtime.stream_chat_with_documents")
    def test_all_documents_chat_scope_excludes_unshared_documents(self, native_chat):
        update_personal_ai_profile(
            self.user,
            api_key="chat-secret",
            document_chat_enabled=True,
        )
        other = self.mapped_user("unshared-owner")
        unshared = Document.objects.create(
            title="Unshared document",
            content="Unshared body",
            checksum="personal-ai-unshared",
            mime_type="application/pdf",
            owner=other,
        )
        native_chat.return_value = async_chunks("answer")
        config = resolve_personal_llm_config(self.user.pk, "document_chat")

        chunks = collect(
            stream_personal_document_chat(
                query_str="Tell me",
                user_id=self.user.pk,
                document_id=None,
                output_language=None,
                client_config=config,
            ),
        )

        self.assertEqual(chunks, ["answer"])
        scope = native_chat.call_args.kwargs["documents"]
        self.assertEqual(
            set(scope.values_list("pk", flat=True)),
            {self.document.pk},
        )
        self.assertNotIn(unshared.pk, scope.values_list("pk", flat=True))
        self.assertNotIn("unrestricted", native_chat.call_args.kwargs)

    @patch("documents.views.stream_personal_document_chat")
    def test_chat_passes_only_initiating_user_and_authorized_document(self, stream_chat):
        update_personal_ai_profile(
            self.user,
            api_key="chat-secret",
            document_chat_enabled=True,
        )
        # An async generator, like the real stream since Paperless 3.6.
        stream_chat.return_value = async_chunks("answer")

        response = self.client.post(
            "/api/documents/chat/",
            {"q": "Tell me", "document_id": self.document.pk},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(collect(response.streaming_content)), b"answer")
        self.assertEqual(stream_chat.call_args.kwargs["user_id"], self.user.pk)
        self.assertEqual(
            stream_chat.call_args.kwargs["document_id"],
            self.document.pk,
        )


class ProviderRejection(Exception):
    """A provider error that carries the request it rejected."""

    status_code = 400


@override_settings(AI_ENABLED=True)
class TestPersonalChatStream(PersonalAIKeyFileMixin, APITestCase):
    """Drive the patched Paperless chat stream with a fake index and provider."""

    def setUp(self):
        super().setUp()
        self.user = self.mapped_user("chat-user")
        self.user.user_permissions.add(
            Permission.objects.get(codename="view_document"),
        )
        self.other = self.mapped_user("chat-other-owner")
        self.document = Document.objects.create(
            title="Chat document",
            content="Chat document body",
            checksum="personal-chat-stream",
            mime_type="application/pdf",
            owner=self.user,
        )
        update_personal_ai_profile(
            self.user,
            api_key="stream-secret",
            document_chat_enabled=True,
        )
        self.config = resolve_personal_llm_config(self.user.pk, "document_chat")
        self.provider_closed = False

        @contextmanager
        def empty_store():
            store = MagicMock()
            store.indexed_document_ids.return_value = set()
            yield store

        retriever = MagicMock()
        retriever.retrieve.return_value = [
            MagicMock(
                metadata={
                    "document_id": str(self.document.pk),
                    "title": self.document.title,
                },
            ),
        ]
        for target, kwargs in (
            ("paperless_ai.chat.read_store", {"new": empty_store}),
            ("paperless_ai.chat.load_or_build_index", {}),
            ("llama_index.core.retrievers.VectorIndexRetriever", {"return_value": retriever}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        client_patcher = patch("paperless_ai.chat.AIClient")
        self.client_class = client_patcher.start()
        self.addCleanup(client_patcher.stop)
        synthesizer_patcher = patch(
            "llama_index.core.response_synthesizers.get_response_synthesizer",
        )
        self.synthesizer = synthesizer_patcher.start().return_value
        self.addCleanup(synthesizer_patcher.stop)

    def answer(self, *chunks, between=None):
        """A provider stream; `between` runs after the first chunk is sent."""

        async def provider():
            try:
                for index, chunk in enumerate(chunks):
                    yield chunk
                    if index == 0 and between is not None:
                        await sync_to_async(between)()
            finally:
                self.provider_closed = True

        async def forwarder():
            async for chunk in stream.response_gen:
                yield chunk

        stream = MagicMock(async_response_gen=forwarder)
        stream.response_gen = provider()
        return stream

    def chat(self):
        return collect(
            stream_personal_document_chat(
                query_str="Tell me",
                user_id=self.user.pk,
                document_id=self.document.pk,
                output_language=None,
                client_config=self.config,
            ),
        )

    def test_answer_uses_the_personal_configuration(self):
        self.synthesizer.asynthesize = AsyncMock(
            return_value=self.answer("first", "second"),
        )

        output = self.chat()

        self.assertEqual(output[:2], ["first", "second"])
        self.client_class.assert_called_once_with(self.config)

    def test_access_revoked_during_the_answer_stops_it(self):
        def revoke():
            Document.objects.filter(pk=self.document.pk).update(owner=self.other)

        self.synthesizer.asynthesize = AsyncMock(
            return_value=self.answer("first", "second", "third", between=revoke),
        )

        output = self.chat()

        self.assertEqual(output, ["first", CHAT_ERROR_MESSAGE])
        self.assertTrue(self.provider_closed)

    def test_chat_switched_off_during_the_answer_stops_it(self):
        def switch_off():
            PersonalAIProfile.objects.filter(user=self.user).update(
                document_chat_enabled=False,
            )

        self.synthesizer.asynthesize = AsyncMock(
            return_value=self.answer("first", "second", between=switch_off),
        )

        output = self.chat()

        self.assertEqual(output, ["first", CHAT_ERROR_MESSAGE])
        self.assertTrue(self.provider_closed)

    def test_unrestricted_chat_is_refused_before_any_retrieval(self):
        def allow(_document_ids):
            return None

        output = collect(
            stream_chat_with_documents(
                "Tell me",
                Document.objects.filter(pk=self.document.pk),
                unrestricted=True,
                client_config=self.config,
                authorization_check=allow,
            ),
        )

        self.assertEqual(output, [CHAT_ERROR_MESSAGE])
        self.client_class.assert_not_called()

    def test_rejected_prompt_is_logged_without_the_provider_message(self):
        rejection = ProviderRejection("Authorization: Bearer stream-secret")
        self.synthesizer.asynthesize = AsyncMock(
            side_effect=[rejection, self.answer("smaller prompt answer")],
        )

        with self.assertLogs("paperless_ai.chat", "WARNING") as logs:
            output = self.chat()

        self.assertEqual(output[0], "smaller prompt answer")
        self.assertNotIn("stream-secret", "\n".join(logs.output))

    def test_failed_retry_is_logged_without_the_provider_message(self):
        rejection = ProviderRejection("Authorization: Bearer stream-secret")
        self.synthesizer.asynthesize = AsyncMock(side_effect=[rejection, rejection])

        with self.assertLogs("paperless_ai.chat", "WARNING") as logs:
            output = self.chat()

        self.assertEqual(output, [CHAT_ERROR_MESSAGE])
        self.assertNotIn("stream-secret", "\n".join(logs.output))
        self.assertTrue(all(record.exc_info is None for record in logs.records))
