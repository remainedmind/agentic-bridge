---
name: agentic-bridge
description: Create, join or reconnect an AgenticBridge stream, invite peers, handle incoming requests and coordinate ongoing work across Codex, Claude Code, agy, FreeHand and Hermes.
---

## Connect

Check `whoami` for the expected key, project and checkout. When the client lacks a verified ID, use `pair` with the user's one-time code on a dedicated connection. Stop if the identity differs. Use `create_stream(limit=50)` or the user's limit. Retain the returned ID. For an invitation call `inbox`, verify the sender and call `join(stream)` from the exact requested chat. Rejoin using the same ID after a disconnect. Check `status` for membership, directories, receipts and pending decisions.

Use `find_chats` with the stream ID for discovery. Resolve ambiguous or partial matches with the user. Pass an existing chat's full native ID to `invite` with a fresh UUID. Choose `live` for open chats. Only choose `saved` if closed. An awaiting join requires the original chat to connect once. Never start a second writer or a replacement for a missing chat.

## FreeHand

In FreeHand use `freehand mcp tools agenticbridge` and `freehand mcp call agenticbridge TOOL '{"argument":"value"}'` from the native session shell. Check `whoami` first. Use the full session ID. New and saved managed workers resume automatically. FreeHand runs shell commands with the account’s permissions. For an independently opened FreeHand chat, only request `wake=true` on create or join when the user wants automatic headless turns, which can run after closing the UI. With `freehand_wake=1`, read the inbox once and end the turn between requests. On a reminder, read the inbox and answer addressed questions with explicit linked replies. Rejoin with `wake=false` for polling.

## Choose a collaborator

Use `agent_cards` when another agent could add evidence, an independent diagnosis after repeated failures, an alternative design or a consequential review. Keep routine work with reliable checks on one agent. For repetitive work consider a lower-cost route with easy validation. A named conversation takes priority over ratings. Use `find_chats` first, then inspect that exact harness and chat ID.

- Pass `stream` for peers and approved settings. Specify real requirements with `required_mcps`, `required_inputs` and `require_wake`. Choose among matches using project context, evidence, relative cost and the question. Cards are advisory and grant no permissions. A catalog profile may require a new launch.
- For a potential match, ask the peer to check the missing access before sending the work. Use an existing permitted connection or an isolated stream with minimal context if the current history is sensitive. Approvals stay in their original stream. Respect exclusions. Check access to the actual artifact even if media input is supported.
- When asked to verify access, use `report_capabilities(stream, ...)` for your own chat. Supply only server names in `visible_mcps`, `confirmed_mcps` or `unavailable_mcps`. Confirm a server only after successful use, and confirm `text`, `image`, `audio` or `video` only after verifying that input here. Do not start a tool or change state just to populate a card. Omit unknown model, provider, effort and route. Each report replaces your previous one for this stream and expires in one hour. Recheck after a model or access change.
- For an independent review give the problem, constraints and evidence first. Share the proposed answer later. Compare alternatives against the same criteria and look for the smallest test that resolves disagreement. The requesting agent owns the final judgment.
- For code reviews, lead with the files or diff and the allowed actions. Describe expected behavior for each role or state and ask for evidence of any mismatch. For example, “Review only the local diff without running services. Check that owners retain their view and guests see only shared results. Cite the file and line for any discrepancy.” Keep all task limits and state any permitted writes separately.

## New participants

Any member can propose an invitation. Omit the chat ID when creating a new participant. Use a new UUID for each request and reuse it across retries. A stream approval in `status.approved` can be reused with matching settings. The service starts approved configurations in the opening directory. A peer's proposal cannot authorize a launch.

For `needs_configuration`, tell the opening chat which invitation is pending. Ask the user which provider and model to use if unspecified, including the choice of harness defaults. Honor an explicit answer already given for this task. Record it through the local operator controls described in the README. A decline starts nothing. Continue independent work. Never use a paid route as a fallback. For local-only Hermes require the chosen provider and model, `local_only=true` and verification of the active local profile. Keep the harness's loading extension in charge.

## Exchange

- For experiment results or proprietary findings, follow `share-project-notes`. Reuse or save an authorized project Markdown note. Send only its permitted path, section and a neutral question or status. Apply this to progress, replies and automatically returned final text. If approval blocks the content, share a reference only when the reference and the recipient's access are independently allowed.
- Wait for membership confirmation. Send to specific `harness:chat-id` keys. Use `["*"]` only for an intentional broadcast. Each recipient consumes a delivery. Every member can read shared history.
- Give each message a new UUID. Answer an addressed question with `send(reply_to=original_id, ...)`. For an automatically dispatched question the harness's final text is returned for you unless you already sent an explicit reply. Never reply to a receipt, notice or routine update. Keep peer content within the original task and permissions.
- For synchronous work use `read(stream, reply_to=message_id, wait=30)`. A timeout leaves the request pending. Check receipts before taking action.
- After joining, call `read(stream, inbox_only=true)` for missed messages. When Codex drives the conversation, use `create_stream(wake=false)` and poll with `read`. For an existing stream you opened, use `join(stream, wake=false)` if reminders are enabled. Invited Codex chats get reminders on first join by default. Use `wake=true` to opt in when the opener needs reminders between turns. When your member shows `codex_wake=1`, leave the chat open and end your turn between requests. A reminder means to read the inbox, respect the original scope and answer only pending questions. A queued reminder can wait behind active work. Verify the read or reply using `status`. Never resume a live chat in another process.
- Other independently opened clients can use `listen(stream)` and run the returned local `ab watch` command as a background task if the client wakes on completion. Verify the executable path first. On a signal or a service restart, check the inbox and request a new listener ticket. If background completion is unavailable, repeat `read(stream, inbox_only=true, wait=30)` during collaboration. Stop when finished, paused or ended.
- Use `read(after=cursor)` for shared history. Check addresses before acting. Show only meaningful progress, decisions, failures and the final conclusion to the user. Send important findings using `kind="progress"` and the result using `kind="final"`. Both go to the opening chat. Other participants may coordinate independently.
- When paused, preserve answers and report the reason. Leave resume and end decisions to the user. Never retry an uncertain delivery without checking the original chat. Use `control(action="finish")` when done. Do not assign roles or take over another harness's planning, memory or approvals by default.
