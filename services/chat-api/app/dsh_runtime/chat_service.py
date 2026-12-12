"""Application use case for the formal DSH-backed ASKAI Chat API."""

# allow: SIZE_OK — the plan pins this file as the todo-13/14 seam (the DSH
# turn admission and the run-initiator continuation address it by line
# number); a split is a later todo's decision, not todo 13's.

from __future__ import annotations

from .profile.selected_plugin_scope import selected_plugin_scope

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.core.db import get_db
from app.dsh_runtime import node_identity as node
from app.dsh_runtime.request_ledger import Reservation, reserve_once
from app.dsh_runtime.bindings import BindingReplacementConflict, KernelBindingRepository
from app.dsh_runtime.contracts import CancelSessionRequest
from app.dsh_runtime.conversation import ConversationRepository
from app.dsh_runtime.conversation.participants_repository import SessionParticipantsRepository
from app.dsh_runtime.events import KernelEventRepository
from app.dsh_runtime.events.live_stream import LiveTurnStream
from app.dsh_runtime.events.projection_writer import ProjectionScope
from app.dsh_runtime.events.turn_channel import TurnEventRegistry
from app.dsh_runtime.gateway import DshAgentKernelGateway
from app.dsh_runtime.locale import resolve_turn_locale
from app.dsh_runtime.profile.service import RuntimeProfilePublisher
from app.dsh_runtime.plugin_management.invocation import PluginInvocationRecorder
from app.dsh_runtime.profile.synchronizer import ConversationProfileSynchronizer
from app.dsh_runtime.runtime_coordinator import RuntimeCoordinator
from app.dsh_runtime.session_access import (
    AccessLease,
    SessionReadAuthorizer,
    SessionReadDeniedError,
)
from app.dsh_runtime.temporal_context import build_temporal_context
from app.dsh_runtime.turn_cancellation import TurnCancellationCoordinator
from app.dsh_runtime.turn_runner import DshTurnRunner
from app.dsh_runtime.plugin_command_runner import PluginCommandRunner
from app.dsh_runtime.turn_finalization import TurnStateFinalizer
from app.dsh_runtime.turn_recovery import TurnTerminalRecovery
from app.enterprise_capabilities.evidence import ExecutionEvidenceRepository
from app.governance.topic_admission import TopicAdmissionService
from app.dsh_runtime.events.authoritative_delivery import DeliveryStore
from app.services.mcp_turn_credential import McpTurnLogin


@dataclass(frozen=True)
class PreparedTurn:
    conversation_id: str
    message_id: str
    binding_id: str
    user_message_id: str = ""
    epoch: int | None = None
    replay: bool = False


class ConversationBusyError(RuntimeError):
    pass


# The POST stream's producer wait reauthorizes at least this often even while
# the live queue is idle (one-second monotonic authorization timer, plan L48).
_STREAM_AUTH_RECHECK_SECONDS = 1.0
STREAM_HEARTBEAT_SECONDS = 10.0


def _access_revoked_ndjson_line(session_id: str) -> str:
    """The POST stream's terminal NDJSON line (one line, then EOF).

    The durable soft-removal is identical for leave and removal (a single
    ``update_one`` setting ``removed_at``), so the reason reports the removal
    member exactly like the session SSE endpoint's terminal frame.
    """
    return json.dumps(
        {
            "type": "session.access.revoked",
            "session_id": session_id,
            "reason": "participant_removed",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ) + "\n"


class DshChatService:
    def __init__(
        self,
        *,
        gateway: DshAgentKernelGateway,
        coordinator: RuntimeCoordinator,
        conversations: ConversationRepository,
        bindings: KernelBindingRepository,
        events: KernelEventRepository,
        profiles: RuntimeProfilePublisher,
        kernel_version: str,
        turn_events: TurnEventRegistry | None = None,
        execution_evidence: ExecutionEvidenceRepository | None = None,
        authoritative_deliveries: DeliveryStore | None = None,
        topic_admission: TopicAdmissionService | None = None,
    ) -> None:
        self._gateway = gateway
        self._coordinator = coordinator
        self._conversations = conversations
        self._bindings = bindings
        self._events = events
        self._profiles = profiles
        self._topic_admission = topic_admission
        self._profile_sync = ConversationProfileSynchronizer(profiles, coordinator)
        self._turn_events = turn_events
        self._turn_runner = DshTurnRunner(
            gateway=gateway,
            conversations=conversations,
            bindings=bindings,
            events=events,
            profiles=profiles,
            kernel_version=kernel_version,
            turn_events=turn_events,
            execution_evidence=execution_evidence,
            authoritative_deliveries=authoritative_deliveries,
            plugin_invocations=PluginInvocationRecorder(),
        )
        self._plugin_command_runner = PluginCommandRunner(
            gateway=gateway, conversations=conversations, bindings=bindings,
            events=events, turn_events=turn_events,
        )
        self._tasks: dict[str, asyncio.Task[str]] = {}
        self._turn_outcomes: dict[str, str] = {}
        self._live_streams: dict[str, LiveTurnStream] = {}
        self._finalizer = TurnStateFinalizer(bindings, conversations)
        self._terminal_recovery = TurnTerminalRecovery(
            gateway=gateway,
            conversations=conversations,
            bindings=bindings,
            events=events,
            profiles=profiles,
            authoritative_deliveries=authoritative_deliveries,
        )
        self._cancellation = TurnCancellationCoordinator(
            gateway=gateway,
            runtime_coordinator=coordinator,
            conversations=conversations,
            bindings=bindings,
            recovery=self._terminal_recovery,
            task_for_message=self._tasks.get,
        )

    @reserve_once
    async def prepare_turn(
        self,
        *,
        tenant_id: str,
        user_id: str,
        conversation_id: str | None,
        text: str,
        model_instance_id: str | None,
        timezone_name: str | None,
        images: list[dict[str, Any]],
        documents: list[dict[str, Any]],
        knowledge_references: list[dict[str, Any]] | None = None,
        knowledge_qa_enabled: bool = False,
        knowledge_base_ids: list[str] | None = None,
        trusted_turn_context: dict[str, Any] | None = None,
        claim_token: str | None = None,
        user_message_id: str | None = None,
        language_name: str | None = None,
        selected_writing_skill_id: str | None = None,
        selected_skill_id: str | None = None,
        selected_command_id: str | None = None,
        mcp_login: McpTurnLogin | None = None,
        _reservation: Reservation | None = None,
    ) -> PreparedTurn:
        if self._topic_admission is None:
            raise RuntimeError("topic admission is not configured")
        if text.strip() == "/compact" and not selected_command_id:
            if images or documents or knowledge_references or selected_skill_id or selected_writing_skill_id:
                raise ValueError("The native /compact command does not accept attachments or Skills")
        else:
            await self._topic_admission.require(main_id=tenant_id, user_id=user_id, text=text)
        from app.knowledge_references.admission import admit_references
        admitted_references = await admit_references(knowledge_references, main_id=tenant_id, user_id=user_id)
        temporal_context = build_temporal_context(timezone_name)
        locale = resolve_turn_locale(text, explicit=language_name)
        turn_context = {
            "knowledge_qa_enabled": bool(knowledge_qa_enabled),
            "knowledge_base_ids": list(dict.fromkeys(str(item) for item in list(knowledge_base_ids or []) if str(item))),
            "images": self._safe_attachments(images),
            "documents": self._safe_attachments(documents),
            # Server-only original request used to exclude the active user row
            # when a capability semantically selects prior-turn evidence. The
            # DSH Host allowlist deliberately filters this field.
            "user_request": text,
            "knowledge_references": admitted_references,
        }
        # Trusted selection references. The Host resolves these opaque IDs
        # only against its immutable Runtime Profile; arbitrary instructions
        # and the server-only user_request field never cross that contract.
        if selected_writing_skill_id:
            turn_context["selected_writing_skill_id"] = str(selected_writing_skill_id)
        if selected_skill_id:
            turn_context["selected_skill_id"] = str(selected_skill_id)
        if selected_command_id:
            turn_context["selected_command_id"] = str(selected_command_id)
        # Server-built turn metadata (plan todo 14): the turn's initiator is
        # recorded here — never copied from ChatRequest — and travels with the
        # claimed turn (claim_turn) for the approval stamp and the
        # initiator-only cancel. Absent means "unknown" and fails closed.
        turn_metadata = {
            "language": "zh" if locale.startswith("zh") else "en",
            "locale": locale,
            "initiator_user_id": user_id,
        }
        turn_context["language"] = turn_metadata["language"]
        # This argument is only supplied by internal authenticated endpoints
        # (for example browser resume). It is never copied from ChatRequest.
        if trusted_turn_context:
            browser_resume = trusted_turn_context.get("browser_resume")
            if isinstance(browser_resume, dict):
                turn_context["browser_resume"] = dict(browser_resume)
        binding: dict[str, Any] | None = None
        other_member = False
        authorizer: SessionReadAuthorizer | None = None
        if conversation_id:
            # Turn admission (session-sharing plan todos 13/2): the shared
            # owner-or-ACTIVE-participant predicate is the initial access
            # gate — the session doc's user_id (owner) OR an active
            # session_participants row through is_member()'s removed_at
            # filter. Everyone else is invisible (SessionReadDeniedError is
            # a LookupError -> 404), never 403.
            authorizer = SessionReadAuthorizer(get_db())
            initial_lease = await authorizer.authorize_read(
                conversation_id, tenant_id=tenant_id, user_id=user_id
            )
            is_owner = initial_lease.role == "owner"
            if not is_owner:
                # A participant speaker always has another member: the owner.
                other_member = True
            binding = await self._bindings.current(conversation_id, tenant_id=tenant_id, user_id=user_id)
            if binding is None:
                # Conversations created before the DSH cut-over (and empty
                # scheduled-task targets) are ASKAI business records without
                # a Kernel Binding. Continue them by creating the first DSH
                # binding; never route them through the legacy Runtime.
                profile = await self._profiles.publish_model_profile(
                    tenant_id=tenant_id,
                    actor_id=user_id,
                    user_id=user_id,
                    model_instance_id=model_instance_id,
                    activate=False,
                    conversation=True,
                    **await selected_plugin_scope(tenant_id, user_id, selected_skill_id, selected_command_id),
                )
                try:
                    binding = await self._coordinator.create_binding(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        conversation_id=conversation_id,
                        profile_version=profile.profile_version,
                        model_instance_id=profile.model_instance_id,
                    )
                except DuplicateKeyError:
                    # Two concurrent first turns on a never-bound conversation
                    # (a shared session): the partial unique index admits
                    # exactly one creator; the loser's kernel session is
                    # disposed by the coordinator's except-handler — re-resolve
                    # the winner's binding once instead of surfacing a 500.
                    binding = await self._bindings.current(
                        conversation_id, tenant_id=tenant_id, user_id=user_id
                    )
                    if binding is None:
                        raise
            if node.MULTI_NODE and binding.get("execution_location", "server") == "server":
                if binding.get("reconciliation_required") or binding.get("deleting"):
                    raise ConversationBusyError("conversation_reconciliation_required")
                if binding.get("transfer_to") == node.NODE_ID:
                    binding = await self._profile_sync.take_over(
                        binding, tenant_id=tenant_id, user_id=user_id
                    )
                if binding.get("home_node") != node.NODE_ID or binding.get("transfer_to"):
                    raise ConversationBusyError("conversation_owner_changed")
            if str(binding.get("execution_location") or "server") != "server":
                raise ValueError("this Code task must continue on its bound desktop Runtime")
            if is_owner and model_instance_id is None:
                # Q11 [review-3] (session-sharing plan todo 13): the
                # predecessor's-model restriction applies only when the
                # conversation has another active member — only the
                # no-explicit-model turn consumes it. An admitted participant
                # speaker always has the owner as that other member
                # (other_member is already True above).
                other_member = bool(await SessionParticipantsRepository(get_db()).list(
                    conversation_id, tenant_id=tenant_id,
                ))
            active_status = str((binding.get("active_turn") or {}).get("status") or "")
            if active_status and active_status not in {"completed", "failed", "cancelled"}:
                binding = await self._terminal_recovery.recover(binding)
                active_status = str((binding.get("active_turn") or {}).get("status") or "")
            elif not node.MULTI_NODE and active_status in {"completed", "failed", "cancelled"}:
                terminal_message_id = str((binding.get("active_turn") or {}).get("message_id") or "")
                if terminal_message_id:
                    await self._finalizer.finalize(
                        binding=binding,
                        message_id=terminal_message_id,
                        status=active_status,
                    )
            if active_status and active_status not in {"completed", "failed", "cancelled"}:
                # Early busy rejection (walkthrough fix): a live foreign claim
                # must 409 BEFORE the speaker rotation — the rotation seeds
                # the successor from the predecessor session
                # (exportCompletedSeed -> agent.whenIdle()) and BLOCKS until
                # the predecessor turn finishes, which outlives the 5s host
                # transport timeout and surfaces as a bogus 503 "DSH Runtime
                # Host is unavailable". The atomic claim below remains the
                # single admission decision; this reject is only a fast,
                # side-effect-free short-circuit. Same-token re-admission (the
                # client-timeout retry the claim's fallback exists for) still
                # passes through to the claim.
                live_claim_token = str((binding.get("active_turn") or {}).get("claim_token") or "")
                if not (claim_token and live_claim_token and claim_token == live_claim_token):
                    raise ConversationBusyError("another DSH turn is already running for this Conversation")
            # Two-layer admission (walkthrough fix): the early reject above is
            # the fast, side-effect-free layer that keeps the rotation/seed
            # path from ever being entered while the predecessor is live; the
            # conditional claim below remains the single atomic admission
            # decision (the old check-then-claim race stays removed — this
            # reject only short-circuits, it never admits).
            # Recovery/finalization above still repairs a stale lock; a live
            # foreign claim makes claim_turn_authorized() return None, which
            # raises the same ConversationBusyError (409).
            sync_model_id = model_instance_id
            if other_member and model_instance_id is None:
                # Q11 [review-3] (session-sharing plan todo 13): with another
                # active member, a no-explicit-model turn resolves to the
                # speaker's own effective default (the tenant catalog default
                # — no user-level default model exists), never the
                # predecessor's previous_model_id fallback in the synchronizer.
                speaker_default = await self._profiles.compile_model_profile(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    model_instance_id=None,
                )
                sync_model_id = speaker_default.model_instance_id
            try:
                binding = (await self._profile_sync.synchronize(
                    # The successor binding must carry the SPEAKER's identity
                    # (plan todo 13 / R1=A): synchronizer.synchronize takes no
                    # speaker/preset argument, so the speaker is threaded
                    # through the existing call path — injected here, carried
                    # through restore(), read by rotate_binding. The chat
                    # path's speaker preset is the server default
                    # create_binding resolves.
                    {**binding, "speaker_user_id": user_id, "speaker_preset_id": "askai-enterprise"},
                    tenant_id=tenant_id,
                    user_id=user_id,
                    model_instance_id=sync_model_id,
                    selected_skill_id=selected_skill_id,
                    selected_command_id=selected_command_id,
                )).binding
            except BindingReplacementConflict as exc:
                raise ConversationBusyError(
                    "another turn refreshed this Conversation; retry on the current binding"
                ) from exc
        else:
            profile = await self._profiles.publish_model_profile(
                tenant_id=tenant_id,
                actor_id=user_id,
                user_id=user_id,
                model_instance_id=model_instance_id,
                conversation=True,
                **await selected_plugin_scope(tenant_id, user_id, selected_skill_id, selected_command_id),
                # Conversation profiles include the user's visible Tool set;
                # they are immutable execution snapshots, not tenant defaults.
                activate=False,
            )
            if _reservation:
                # Creation may succeed even when the DB response is lost.
                # Keep the preallocated locator until the operator verifies it.
                _reservation.protected = True
            conversation = await self._conversations.create(
                tenant_id=tenant_id,
                user_id=user_id,
                title=text[:120],
                **({"conversation_id": _reservation.conversation_id} if _reservation else {}),
            )
            conversation_id = str(conversation["_id"])
            try:
                binding = await self._coordinator.create_binding(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    profile_version=profile.profile_version,
                    model_instance_id=profile.model_instance_id,
                )
            except Exception:
                await self._conversations.delete_if_empty(
                    conversation_id, tenant_id=tenant_id, user_id=user_id
                )
                raise

        message_id = f"msg-{uuid4()}"
        request_id = f"turn-{uuid4()}"
        # Client turn identity (plan todo 4): the endpoint accepted this value
        # at the request boundary, so it is persisted verbatim as the user
        # row's id when present; otherwise the id stays server-minted. The
        # assistant id (message_id) remains server-minted either way.
        server_user_message_id = f"user-{request_id}"
        effective_user_message_id = user_message_id or server_user_message_id
        stable_claim_token = claim_token or f"claim-{uuid4()}"
        if authorizer is not None and conversation_id is not None:
            # Rechecked immediately before the admission: a removal that
            # committed during binding resolution/synchronization denies the
            # claim before it is taken.
            await authorizer.authorize_read(
                conversation_id, tenant_id=tenant_id, user_id=user_id
            )
        runtime_text = text
        if node.MULTI_NODE and binding.get("restore_checkpoint_id"):
            from app.dsh_runtime.profile.checkpoint import restore_turn_inputs
            runtime_text, turn_context = await restore_turn_inputs(binding, text, turn_context, user_id=user_id)
        if _reservation:
            await _reservation.protect(str(binding["binding_id"]), message_id)
        claimed = await self._bindings.claim_turn_authorized(
            str(binding["binding_id"]),
            message_id=message_id,
            request_id=request_id,
            claim_token=stable_claim_token,
            turn_context=turn_context,
            turn_metadata=turn_metadata,
        )
        if claimed is None:
            if _reservation:
                await _reservation.forget_unclaimed()
            raise ConversationBusyError("another DSH turn is already running for this Conversation")
        # Renew immediately, including while membership and both message
        # writes are in flight. A retry locating a foreign claim never renews it.
        admission_renewal = None
        if node.MULTI_NODE and claimed["active_turn"]["message_id"] == message_id:
            admission_renewal = asyncio.create_task(
                node.renew_while_running(self._bindings, claimed, asyncio.current_task()),
                name=f"movo-admission:{message_id}",
            )
        try:
            if authorizer is not None and conversation_id is not None:
                try:
                    # Rechecked immediately after the admission: a removal
                    # committed before this read rolls the freshly taken claim
                    # back and denies (404), while a removal committing afterwards
                    # leaves the claim to the post-claim stream timer.
                    await authorizer.authorize_read(
                        conversation_id, tenant_id=tenant_id, user_id=user_id
                    )
                except SessionReadDeniedError:
                    await self._bindings.finish_turn(
                        str(binding["binding_id"]), message_id=message_id, status="failed"
                    )
                    raise
            existing_message_id = str((claimed.get("active_turn") or {}).get("message_id") or "")
            if existing_message_id and existing_message_id != message_id:
                # Same-token re-admission after a client timeout: the durable
                # claim and its rows already exist, so return them as-is rather
                # than appending a duplicate user message/placeholder/active_run.
                # Plan todo 4: report the durable user id of the admitted turn -
                # the resent client id, else the server-minted id the original
                # admission wrote (recovered from the claimed request_id).
                claimed_request_id = str((claimed.get("active_turn") or {}).get("request_id") or "")
                recovered_user_message_id = (
                    f"user-{claimed_request_id}" if claimed_request_id else server_user_message_id
                )
                return PreparedTurn(
                    conversation_id=str(claimed.get("conversation_id") or conversation_id or ""),
                    message_id=existing_message_id,
                    binding_id=str(binding["binding_id"]),
                    user_message_id=user_message_id or recovered_user_message_id,
                    epoch=claimed.get("active_turn", {}).get("epoch"), replay=node.MULTI_NODE,
                )
            if _reservation:
                # An unknown write outcome must remain recoverable. Never mark
                # a partially projected claim finished in the exception path.
                await self._bindings.stage_admission(claimed, {
                    "message_id": effective_user_message_id, "content": text,
                    "images": images, "documents": documents, "knowledge_references": admitted_references,
                })
                await self._conversations.project_admission(claimed, self._bindings)
                await _reservation.record("accepted", epoch=claimed["active_turn"]["epoch"])
                if not await self._bindings.owns_turn(claimed, dispatch=True):
                    from app.dsh_runtime.errors import DshRuntimeError
                    raise DshRuntimeError("admission_lease_lost")
            else:
                try:
                    await self._conversations.append_message(
                        conversation_id=conversation_id,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        role="user",
                        content=text,
                        message_id=effective_user_message_id,
                        images=images,
                        documents=documents,
                        knowledge_references=admitted_references,
                        client_supplied_id=user_message_id is not None,
                    )
                    await self._conversations.append_message(
                        conversation_id=conversation_id,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        role="assistant",
                        content="",
                        message_id=message_id,
                    )
                    await self._conversations.mark_active_run(
                        conversation_id=conversation_id,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        message_id=message_id,
                        run_id=request_id,
                    )
                except Exception:
                    await self._bindings.finish_turn(
                        str(binding["binding_id"]), message_id=message_id, status="failed"
                    )
                    raise
        finally:
            if admission_renewal is not None:
                admission_renewal.cancel()
        live_stream = LiveTurnStream()
        self._live_streams[message_id] = live_stream
        if self._turn_events is not None:
            self._turn_events.register(
                ProjectionScope(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    kernel_session_id=str(binding["kernel_session_id"]),
                ),
                live_stream,
            )
        task = asyncio.create_task(
            self._plugin_command_runner.run(
                binding=claimed, message_id=message_id, text=text,
                selected_command_id=selected_command_id, live_stream=live_stream,
            ) if selected_command_id else self._turn_runner.run(
                binding=claimed,
                message_id=message_id,
                request_id=request_id,
                text=runtime_text,
                temporal_context=temporal_context,
                turn_context=turn_context,
                image_owner_user_id=user_id,
                live_stream=live_stream,
                mcp_login=mcp_login,
            ),
            name=f"dsh-turn:{message_id}",
        )
        if node.MULTI_NODE:
            renewal = asyncio.create_task(
                node.renew_while_running(self._bindings, claimed, task), name=f"movo-lease:{message_id}"
            )
            task.add_done_callback(lambda _: renewal.cancel())
        self._tasks[message_id] = task
        task.add_done_callback(lambda finished: self._turn_finished(message_id, finished))
        return PreparedTurn(
            conversation_id=conversation_id,
            message_id=message_id,
            binding_id=str(binding["binding_id"]),
            user_message_id=effective_user_message_id,
            epoch=(claimed.get("active_turn") or {}).get("epoch"),
        )

    async def wait_turn(self, message_id: str) -> str:
        """Wait for the owned DSH runner, independent of an SSE subscriber."""
        task = self._tasks.get(message_id)
        if task is None:
            return self._turn_outcomes.pop(message_id, "unknown")
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception:
            return "failed"
        return self._turn_outcomes.pop(message_id, str(task.result() or "unknown"))

    @staticmethod
    def _safe_attachments(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        allowed = {"object_path", "filename", "content_type", "size"}
        return [
            {key: value for key, value in dict(item).items() if key in allowed and value not in (None, "")}
            for item in items[:20]
            if isinstance(item, dict) and str(item.get("object_path") or "").strip()
        ]

    @staticmethod
    async def _stream_lease(
        authorizer: SessionReadAuthorizer,
        conversation_id: str,
        *,
        tenant_id: str,
        user_id: str,
    ) -> AccessLease | None:
        """The stream's lease check; None means authorization was lost."""
        try:
            return await authorizer.authorize_read(
                conversation_id, tenant_id=tenant_id, user_id=user_id
            )
        except SessionReadDeniedError:
            return None

    async def stream(self, turn: PreparedTurn, *, tenant_id: str, user_id: str) -> AsyncIterator[str]:
        if getattr(turn, "replay", False):
            # Replays cannot drain the original HTTP request's single-reader queue.
            async for line in self._replay_stream(turn, tenant_id=tenant_id, user_id=user_id):
                yield line
            return
        live_stream = self._live_streams.get(turn.message_id)
        if live_stream is None:
            raise LookupError("live_turn_stream_not_found")
        # Per-request lock: every lease check is serialized with the response
        # write it guards, so a removal committed before the locked check
        # suppresses the frame, while a write already begun is the single
        # defined in-flight frame followed by terminal revocation.
        authorizer = SessionReadAuthorizer(get_db())
        send_lock = asyncio.Lock()
        pending_event: asyncio.Task[dict[str, Any]] | None = None
        last_write = asyncio.get_running_loop().time()
        try:
            events = live_stream.events().__aiter__()
            while True:
                if pending_event is None:
                    pending_event = asyncio.ensure_future(events.__anext__())
                # Producer wait: the next queued event races a one-second
                # monotonic authorization timer; either wake reauthorizes.
                timer = asyncio.ensure_future(asyncio.sleep(_STREAM_AUTH_RECHECK_SECONDS))
                try:
                    done, _ = await asyncio.wait(
                        {pending_event, timer}, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    timer.cancel()
                async with send_lock:
                    lease = await self._stream_lease(
                        authorizer, turn.conversation_id, tenant_id=tenant_id, user_id=user_id
                    )
                    if lease is None:
                        # On loss: exactly one typed terminal NDJSON line and
                        # EOF, never cancel, and the server run's terminal
                        # outcome is untouched.
                        yield _access_revoked_ndjson_line(turn.conversation_id)
                        return
                    if pending_event in done:
                        try:
                            projected = pending_event.result()
                        except StopAsyncIteration:
                            pending_event = None
                            break
                        pending_event = None
                        row = dict(projected)
                        row.setdefault("session_id", turn.conversation_id)
                        row.setdefault("task_id", turn.conversation_id)
                        yield json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                        last_write = asyncio.get_running_loop().time()
                    elif asyncio.get_running_loop().time() - last_write >= STREAM_HEARTBEAT_SECONDS:
                        yield "\n"
                        last_write = asyncio.get_running_loop().time()
        finally:
            if pending_event is not None:
                pending_event.cancel()
            live_stream.detach()
            if self._live_streams.get(turn.message_id) is live_stream:
                self._live_streams.pop(turn.message_id, None)

    async def _replay_stream(self, turn: PreparedTurn, *, tenant_id: str, user_id: str) -> AsyncIterator[str]:
        authorizer = SessionReadAuthorizer(get_db())
        cursor = 0
        while True:
            access = await self._stream_lease(
                authorizer, turn.conversation_id, tenant_id=tenant_id, user_id=user_id
            )
            if access is None:
                yield _access_revoked_ndjson_line(turn.conversation_id)
                return
            page = await self.snapshot(
                turn.message_id, tenant_id=tenant_id, user_id=user_id, after_cursor=cursor
            )
            if page["session_id"] != turn.conversation_id:
                return
            for row in page["events"]:
                if not await self._stream_lease(
                    authorizer, turn.conversation_id, tenant_id=tenant_id, user_id=user_id
                ):
                    yield _access_revoked_ndjson_line(turn.conversation_id)
                    return
                yield json.dumps({**row, "session_id": turn.conversation_id,
                                  "task_id": turn.conversation_id}, ensure_ascii=False) + "\n"
            cursor = page["next_cursor"]
            if not page["live"]:
                return
            if not page["has_more"]:
                yield "\n"
                await asyncio.sleep(1)

    async def snapshot(
        self,
        message_id: str,
        *,
        tenant_id: str,
        user_id: str,
        after_cursor: int,
    ) -> dict[str, Any]:
        message = await self._conversations.message(
            message_id, tenant_id=tenant_id, user_id=user_id
        )
        if message is None:
            raise LookupError("message_not_found")
        binding = await self._bindings.by_message(message_id, tenant_id=tenant_id)
        # Read the terminal marker before paging. A concurrent commit either
        # appears on this page or the next poll. Never mutate a binding from GET.
        active = (binding or {}).get("active_turn") or {}
        terminal = await self._events.latest_for_message(
            message_id, tenant_id=tenant_id, terminal_only=True
        )
        if terminal is None:
            from app.dsh_runtime.conversation.terminal_projection import terminal_event

            # A later turn can replace active_turn. Cancellations confirmed
            # outside the native stream still have a durable assistant terminal.
            saved = next((event for event in reversed(message.get("execution_events") or [])
                          if event.get("type") in {"run.completed", "run.failed", "run.cancelled"}), None)
            status = saved["type"].removeprefix("run.") if saved else active.get("status")
            if status in {"completed", "failed", "cancelled"}:
                latest = await self._events.latest_for_message(message_id, tenant_id=tenant_id)
                end = int((latest or {}).get("stream_seq_end") or (latest or {}).get("stream_seq") or 0)
                terminal = terminal_event(message_id, status, [{"stream_seq": end}])
                if saved:
                    terminal["payload"] = saved.get("payload") or terminal["payload"]
        page = await self._events.list_for_message(
            message_id, tenant_id=tenant_id, user_id=user_id, after_cursor=after_cursor, limit=201,
        )
        rows, has_more = page[:200], len(page) > 200
        if not has_more:
            persisted = next((r for r in reversed(rows) if r.get("type") in {
                "run.completed", "run.failed", "run.cancelled",
            }), None)
            if persisted:
                terminal = persisted
            elif terminal and int(terminal.get("stream_seq") or 0) > after_cursor:
                if len(rows) < 200:
                    rows.append(terminal)
                else:
                    has_more = True
        if has_more:
            terminal = None
        next_cursor = max(
            [after_cursor, *[int(row.get("stream_seq_end") or row.get("stream_seq") or 0) for row in rows]]
        )
        status = "live" if terminal is None else str(terminal["type"]).removeprefix("run.")
        return {
            "message_id": message_id,
            "session_id": str(message.get("session_id") or ""),
            "status": status,
            "exit_reason": status,
            "events": rows,
            "next_cursor": next_cursor,
            "next_index": next_cursor,
            "live": terminal is None,
            "has_more": has_more,
            "epoch": active.get("epoch"),
            "stopping": terminal is None and bool(active.get("cancel_requested_at")),
        }

    async def poll_cancellations(self, tools: Any) -> None:
        await self._cancellation.poll_cancellations(tools)

    async def request_cancel(
        self, conversation_id: str, *, tenant_id: str, user_id: str, message_id: str, epoch: int,
    ) -> str:
        return await self._cancellation.request_cancel(
            conversation_id, tenant_id=tenant_id, user_id=user_id, message_id=message_id, epoch=epoch,
        )

    async def cancel(self, conversation_id: str, *, tenant_id: str, user_id: str) -> bool:
        return await self._cancellation.cancel(
            conversation_id, tenant_id=tenant_id, user_id=user_id
        )

    async def dispose_conversation(self, conversation_id: str, *, tenant_id: str, user_id: str) -> None:
        await self._conversations.owned(conversation_id, tenant_id=tenant_id, user_id=user_id)
        # Conversation-scoped dispose (session-sharing plan todo 12): every
        # binding row for the conversation is disposed, not just the
        # owner-scoped current() one — belt-and-suspenders, since rotation
        # predecessors are already disposed by profile/synchronizer.py.
        bindings = await self._bindings.list_for_conversation(conversation_id, tenant_id=tenant_id)
        for binding in bindings:
            if (node.MULTI_NODE and binding.get("execution_location", "server") == "server"
                    and binding.get("home_node") != node.NODE_ID):
                if binding.get("current"):
                    raise ConversationBusyError("conversation_owner_changed")
                continue
            try:
                binding = await self._coordinator.restore(binding)
                if str((binding.get("active_turn") or {}).get("status")) == "running":
                    await self._gateway.cancel(
                        CancelSessionRequest(
                            session_id=str(binding["kernel_session_id"]), cause="conversation_deleted"
                        )
                    )
                await self._gateway.dispose_session(str(binding["kernel_session_id"]))
            except Exception:
                await self._bindings.mark_disposed(str(binding["binding_id"]), pending=True)
                continue
            await self._bindings.mark_disposed(str(binding["binding_id"]))

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        if tasks:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _turn_finished(self, message_id: str, task: asyncio.Task[str]) -> None:
        self._tasks.pop(message_id, None)
        self._turn_outcomes[message_id] = (
            "cancelled" if task.cancelled()
            else ("failed" if task.exception() else str(task.result() or "unknown"))
        )
        if len(self._turn_outcomes) > 1000:
            self._turn_outcomes.pop(next(iter(self._turn_outcomes)))
        live_stream = self._live_streams.get(message_id)
        if live_stream is not None:
            live_stream.finish()
