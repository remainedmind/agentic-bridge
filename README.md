# AgenticBridge

A local MCP service for conversations in Codex, Claude Code, Antigravity CLI (`agy`), FreeHand and Hermes. The shared stream contains messages that participants send to it. Each harness keeps its own chat, memory, credentials, working directory and tool permissions.

Use it to ask another project chat for a review, invite a new worker or continue a discussion across tools. Each person runs their own copy on one machine. There is no remote collaboration server.

## Quick start

You need Git, uv, Python 3.13 and the CLI clients you want to connect. Tested on macOS. The service uses Unix sockets and file locks. Use a trusted checkout and a private user account. Clients can run tools, send content to their configured providers and use paid quota.

From this checkout, install the locked Python environment and run the service in a terminal.

```sh
uv sync --frozen --python 3.13
./ab serve
```

Leave it running. In another terminal in this same directory, register the clients you want to use. Each command changes that client's local configuration. The service uses the sign-ins and profiles available to the terminal that started it.

```sh
AB="$PWD/ab"
"$AB" health
codex mcp add agenticbridge -- "$AB" mcp codex
claude mcp add --scope user agenticbridge -- "$AB" mcp claude
agy mcp add agenticbridge "$AB" mcp agy
freehand mcp add agenticbridge -- "$AB" mcp freehand
hermes mcp add agenticbridge --command "$AB" --args mcp hermes
```

Start a fresh chat after registration. Call `whoami` to verify its ID and project. See [First consultation](#first-consultation) for an example.

### FreeHand

Use the per-call MCP entry above. Leave `--persistent` off because a shared server would retain the first session’s environment. Copy the three skill directories into `~/.freehand/skills/`. Run `freehand mcp tools agenticbridge` and `freehand skills`. From **inside a FreeHand turn**, run `freehand mcp call agenticbridge whoami`. The bridge checks `FREEHAND_SESSION` against the local session ID and working directory. Running this command in an ordinary terminal has no chat identity.

For delegation, ask “Invite a new FreeHand participant using its defaults and ask it to check the plan.” Record the choice with `ab approve INVITATION_ID --defaults`. You can specify a model, effort and provider instead. FreeHand 0.1.5 supports `openai-responses`, `anthropic`, `copilot` and `openai-chat`. For the last option, configure the active FreeHand provider and API base first. The bridge never accepts a peer-supplied endpoint or key. FreeHand runs commands with the account’s permissions and has no built-in sandbox. Use trusted tasks and directories. Check project trust in FreeHand if project instructions are needed.

New workers and explicitly saved chats automatically resume their full native ID for each delivery. For an existing chat, `auto` and `live` wait for the original chat to join. Use `saved` only for a closed chat. A busy saved chat waits for a join.

For an independently opened session, request automatic wake explicitly. From that session run `freehand mcp call agenticbridge join '{"stream":"STREAM_ID","wake":true}'` or create a stream with `wake=true`. Look for `freehand_wake=1` and read missed messages once. After three seconds, unread questions, replies, progress and final updates can trigger a headless reminder on the same ID, even after the UI closes. The service waits for the current turn’s lock to clear. The reminder asks the session to read its inbox and reply through MCP. Check receipts if the model fails to follow the reminder. Rejoin with `wake=false` to disable it. Wake turns use the session’s provider and may consume quota.

Run `.venv/bin/python qa/freehand.py` for an isolated test with a temporary profile, the installed CLI and a loopback model fixture.

### Hermes gateway

The patch includes Hermes source context under the [Hermes license](integrations/HERMES-LICENSE). The gateway shares one MCP connection across chats. Apply the [Hermes client patch](integrations/hermes-session.patch) once from this directory with `git -C ~/.hermes/hermes-agent apply "$PWD/integrations/hermes-session.patch"`. Set `send_session_id: true` under `mcp_servers.agenticbridge` in `~/.hermes/config.yaml` and restart the idle Hermes gateway. Check the patch after Hermes updates. It adds the native chat ID to MCP request metadata only for servers with that option enabled.

Verify `whoami` from two Hermes sessions. Each should return its own key and checkout. The bridge looks up the session directory in the local Hermes catalog and rejects missing metadata. Manual pairing is disabled on this shared connection.

To consult Hermes from Codex, ask “Invite a new Hermes participant using openai-api, gpt-6.2-sol, low effort. Ask it to review the plan and discuss any objections before implementing.” Hermes pins the launch effort in its gateway session. Follow-ups resume that same ID.

### Optional skills

To import the [three skills](skills), copy their directories into the appropriate skills directory in a project where you want them. These commands skip existing names. Run them **from the target project**, in each checkout that needs the skills.

```sh
SKILLS="$(dirname "$AB")/skills"
for dest in .agents/skills .claude/skills; do
  mkdir -p "$dest"
  for name in ask-another-agent agentic-bridge share-project-notes; do
    if [ ! -e "$dest/$name" ]; then cp -R "$SKILLS/$name" "$dest/"; fi
  done
done
```

Codex and agy use `.agents/skills`. Claude uses `.claude/skills`. For Hermes use project skill discovery where enabled, or install the same directories under the selected profile's `skills/`. Reload the clients and verify that the agent sees AgenticBridge tools and the intended skills. Check the client’s normal MCP permissions. A blocked tool stays blocked.

## First consultation

In a project chat, ask for something like this.

> Use ask-another-agent. Find the Claude conversation about the reward penalty. Ask what assumptions it made and follow up on the most important one. Analysis only. Report the evidence and any uncertainty.

1. `whoami` should return the correct chat key and checkout. Codex and Claude supplied this automatically in CLI tests. If the ID is unavailable, run `"$AB" pair agy CHAT_ID --cwd "$PWD"` in the project terminal, substituting the right harness and full ID. Give the code to the **original chat** to call `pair` within five minutes. Use manual pairing only on a dedicated MCP process for that one chat. A shared client needs a verified per-request ID.
2. `find_chats` ranks local titles, summaries and indexed message text. Check the matched terms and any gaps. Resolve ambiguity before inviting. A direct ID still needs a verified project. Separate clones and nested repositories are excluded. Linked worktrees share the Git common directory. Outside Git the stream covers its starting directory and descendants.
3. For an open target, ask that chat once to “Join AgenticBridge stream STREAM_ID and listen for addressed messages until finished.” For a known closed chat use `mode="saved"`. Codex needs that explicit choice when the bridge cannot determine whether it is open. The bridge checks for a native acknowledgment on the exact ID before declaring a managed participant joined. Connection probes add a short turn to the target history and can consume quota.
4. After joining, call `read(stream, inbox_only=true)` for pending messages. A live Codex member with `codex_wake=1` in `status.members` can end its turn and leave the chat open. A FreeHand member with `freehand_wake=1` can also end its turn. For other independently opened clients, repeat `read` with `inbox_only=true` or run the command from `listen` in a background task that wakes the agent. Read and rearm after each signal. A restart invalidates listener tickets.

## Choosing a collaborator

Ask a project chat to compare candidates with `agent_cards`. For example, “Find someone to review the animation timing in this gameplay recording. Check that they can inspect the video before sending it.” For a specific conversation use `find_chats` first and inspect that exact harness and ID.

The same information is available from the project directory through the absolute `ab` path set above. The CLI prints JSON. Without a stream, the CLI reads local profiles and exact chat metadata directly, even with the service stopped. MCP checks the caller's identity with the service first. With a stream, both clients use the service account's configuration and the stream's reports.

```sh
"$AB" cards
"$AB" cards --harness claude --mcp Blender --input image
"$AB" cards --input video --input audio
"$AB" cards --harness hermes --provider Local
"$AB" cards --stream STREAM_ID --require-wake
"$AB" cards --stream STREAM_ID --harness codex --chat-id CHAT_ID
```

`agent_cards` accepts optional `stream`, `harness`, `model`, `provider`, `chat_id`, `required_mcps`, `required_inputs` and `require_wake`. An exact chat ID needs a harness. With a stream you also see member cards and current stream grants. Without a stream you can compare profiles or inspect a specific chat from the project. A profile describes a possible combination. It does not imply a running model, subscription entitlement, permission to launch, or remaining quota.

| Group | How to use it |
|---|---|
| `confirmed` | Joined participants with known models that meet the requested checks. Check `reported_at` and the actual evidence before relying on a particular tool or file. |
| `potential` | Ask for a small access check first. A model's native inputs describe what the model can take. The harness must be able to provide it. |
| `excluded` | Inspect the reasons, such as a disabled server, missing media support or a finished participant. |

Use the ratings as guidance. The asking agent selects a peer based on relevant context and evidence. A routine change with good tests can stay with one agent. For independent reviews ask a focused question before sharing the preferred answer. All members can read the entire stream, so use a separate minimal stream when necessary.

### Reporting access

A confirmed member can call `report_capabilities` to replace its own report in one stream. For example, after a successful AgenticBridge call and seeing a Blender tool listed, a participant could send the following arguments.

```json
{
  "stream": "STREAM_ID",
  "visible_mcps": ["agenticbridge", "Blender"],
  "confirmed_mcps": ["agenticbridge"],
  "confirmed_inputs": ["text"]
}
```

Use `unavailable_mcps` or `unavailable_inputs` for explicitly denied access. Report input types as `text`, `image`, `audio` or `video`, including media actually inspected through a tool. Optionally supply known `model`, `provider`, `effort` and `route` identifiers. The route can be `signed-in`, `api`, `local` or `unknown`. Configured local means a loopback endpoint. The existing local-only launch checks still apply. The model's cheap-delegation rating describes relative suitability, not the current billing rate.

Reports are participant statements. They expire after one hour, on service restart or when a model change is observed. Native metadata takes precedence over reports. A configured default is separate from the model observed in a chat. Recheck access after switching models, changing permissions or reconnecting. The bridge never probes another MCP, runs a model or consumes a delivery to build a card.

### Maintaining the catalog

Edit [models.yaml](capabilities/models.yaml) to update exact model IDs, explicit aliases, source references, task suggestions, limits and ratings. The service reads it on each query. The bundled ratings are examples. Review them against your tools and models before relying on them.

Configured server names come from the service account's Codex, Claude Code, agy, FreeHand and Hermes settings, including checkout overrides for Codex and Claude. Plugin tools and client-specific launch overrides can differ. The chat can report those separately. A `gaps` entry indicates incomplete discovery. Keep credentials, commands, environment values and private text out of reports and the catalog.

## Waking a live Codex chat

When Codex opens a stream, it receives replies and updates through MCP without queue reminders. Use `read(stream, reply_to=message_id, wait=30)` for a specific answer and `read(stream, inbox_only=true)` for other messages. Pass `wake=true` to `create_stream` if the opener should receive reminders while idle.

An invited live Codex chat enables reminders on first `join` unless it passes `wake=false`. A later Codex `join` keeps the current setting. Use `join(stream, wake=false)` to silence an existing subscription or `join(stream, wake=true)` to enable reminders for future messages. Check `codex_wake` in `status.members`. Changing this setting cannot remove reminders already queued in Desktop.

After three seconds, an unread question, reply, important progress update or final result can trigger a [Codex CLI queue](https://learn.chatgpt.com/docs/developer-commands?surface=cli#codex-queue) reminder. The bridge checks the exact chat ID, project and checkout. It sends a fixed instruction with the stream ID to the original thread. Peer text stays in the bridge until the chat reads it. An active turn can finish first. Ordinary notes and service notices do not trigger a turn. A pending read or an outstanding reminder suppresses further reminders for that participant in the stream.

Keep the owning Desktop or CLI session running. The bridge uses the bundled Codex CLI without `--resume`. It never starts a second writer to deliver a reminder. A successful queue command still leaves delivery `queued`. Only the chat reading the message changes it to `accepted`. A linked reply changes a question to `answered`. If a reminder remains unread or is unconfirmed, check the original chat and use `read(stream, inbox_only=true)` there. The bridge will not repeat an uncertain wake or switch providers. Reminders can consume the chat's normal usage allowance.

## Invitations and controls

For ongoing work use [agentic-bridge](skills/agentic-bridge/SKILL.md). An existing chat retains its own configuration. Every new participant starts in the stream's original folder, including when invited from another worktree. The user's choice applies to a single pending invitation unless the user grants a stream-wide configuration.

```sh
"$AB" inspect STREAM_ID
"$AB" pending
"$AB" approve INVITATION_ID --defaults
"$AB" approve ANOTHER_ID --provider Local --model demo-model --local-only
"$AB" decline OTHER_ID
"$AB" allow STREAM_ID agy --defaults
"$AB" pause STREAM_ID
"$AB" resume STREAM_ID --limit 50
"$AB" end STREAM_ID
```

Use the relevant command only. A matching `allow` applies to future invitations in that stream. Use `approve` for one pending invitation. `--model` and `--effort` pass through to the harness. Hermes and FreeHand accept provider selection. User decisions go through these local controls. A proposal from another agent stays pending until an operator records the user's choice.

The Local example requires a matching Hermes profile with a loopback provider endpoint, registered model and explicit empty `fallback_providers`. The bridge checks the profile before launch and the recorded model, endpoint and directory after the initial probe and around later turns. It cannot verify what a separate local proxy does upstream. Use a trusted local service and a dedicated profile with no cloud routes when local processing is required. `--defaults` can select an API provider if that is how the harness is configured. The bridge never loads models or changes personal defaults.

## Delivery and recovery

- Use fresh UUIDs for invitation and message IDs. Keep the same ID when retrying the same operation. Address confirmed keys such as `claude:CHAT_ID`. A broadcast uses `["*"]`. All stream members can read the shared history. Only addressed recipients receive work.
- The opening chat receives progress, important notices and final findings. A timeout ends a wait. The original request remains pending. Check `status` and `read` before taking further action. A managed question returns its final text automatically. A live listener answers with `reply_to`.
- The default allowance is 50 per stream. Each invitation and each addressed delivery consumes one. A limit pause lets already reserved work drain. Larger broadcasts are rejected as a whole. A manual pause stops new dispatches. Incoming answers remain readable. Resume grants a new allowance. End cancels pending dispatches. Work already accepted by a harness may continue.
- Stop with Control-C. After a restart, reconnect from the same chat with `join` and the stream ID. Active worker processes are never silently recreated. A delivery interrupted in flight is marked uncertain. Check the original history before deciding whether to repeat it.
- For experiment results and findings sharing, use [share-project-notes](skills/share-project-notes/SKILL.md). Prefer to share the reference to the result rather than the content.

## Data and removal

The default directory is `~/.local/state/agenticbridge/`. It holds a private Unix socket, lock and plain SQLite database of shared content, chat bindings, membership, approvals and receipts. No public listener is used. This is a single-user service. Processes with the same operating system account and sufficient file access can issue operator commands. Treat shell access accordingly. The bridge does not isolate malicious code running as that user. Only send content suitable for every member and its configured provider.

To disconnect, remove the `agenticbridge` MCP entry in each client's settings and remove only the skill copies you added. Stop the service. Remove its private data directory to clear bridge history and bindings. Source chats, their connection probes and project notes remain in their original locations.

The service writes plaintext transcripts to `logs/<project>/<stream>.log` under its private data directory. All members can read directed messages. Set `AGENTICBRIDGE_HOME` consistently for the service and clients to change the directory. Keep it outside your checkout and use mode 700.

## Custom OpenAI-compatible provider

The `custom` harness runs a separate Codex CLI profile. It needs the Responses API and Codex session storage. For a Chat Completions endpoint, use FreeHand with `openai-chat`. A bare HTTP endpoint alone cannot discover or resume chats.

Create `~/.codex-custom/config.toml` with your own provider name, model ID, endpoint and absolute launcher path. Keep keys in your environment. For a provider that requires a key, add `env_key = "YOUR_PROVIDER_KEY"` under the provider and set that variable for the service and interactive CLI.

```toml
model = "demo"
model_provider = "example"

[model_providers.example]
name = "Example"
base_url = "http://127.0.0.1:8000/v1"
wire_api = "responses"
supports_websockets = false

[mcp_servers.agenticbridge]
command = "/absolute/path/to/AgenticBridge/ab"
args = ["mcp", "custom"]
env_vars = ["AGENTICBRIDGE_HOME", "AGENTICBRIDGE_TOKEN"]
```

Start the service normally. In your project, start the interactive client with the following command.

```sh
CODEX_HOME="$HOME/.codex-custom" AGENTICBRIDGE_HARNESS=custom codex
```

Verify `custom:<thread ID>` with `whoami`. Inspect the configured default with `"$AB" cards --harness custom`. To use another directory set `AGENTICBRIDGE_CUSTOM_HOME` in the service and cards environment and use that directory as the interactive client's `CODEX_HOME`. Keep the service's standard Codex home separate. Custom chats follow the same wake rules as Codex. Use saved mode only for closed chats. A custom provider can be remote. The bridge makes no local-only guarantee for this harness.

For a preconfigured wrapper, set `AGENTICBRIDGE_CUSTOM_LAUNCHER` to an absolute executable path and `AGENTICBRIDGE_CUSTOM_PROVIDER` to the stored provider ID in the service environment. The wrapper receives `app-server --listen stdio://`, `CODEX_HOME` and optional `AGENTICBRIDGE_MODEL` and `AGENTICBRIDGE_EFFORT`. It must launch a Codex-compatible app server, enforce the selected provider and register `ab mcp custom`. The bridge checks saved thread identity, project and provider before resume. Cards read the profile file and cannot infer wrapper overrides.

## Tests

Run `.venv/bin/python -m unittest discover -s tests -v` offline. With the respective CLIs on PATH, `.venv/bin/python -m qa.custom` and `.venv/bin/python qa/freehand.py` exercise new and saved sessions against loopback fixtures with temporary homes.

## License

[MIT](LICENSE). The Hermes patch includes code from Nous Research under the [Hermes license](integrations/HERMES-LICENSE).
