# Caddy reverse proxy

## Purpose and source-grounded scope
The `CADDY` implementation phase adds a Caddyfile reverse proxy and documentation under `docs/`. The source contract in `phase_impl.py` requires the Caddyfile and guide; the existing phase reference further specifies a placeholder domain, HTTPS, headers, compression, and WebSocket upgrade handling where needed. This configuration should match the application's actual listening port and Docker/network topology. A placeholder domain does not provision DNS or certificates. Inspect Compose and runtime configuration first, follow the parent workflow's access policy, and ask `ask_user` if the intended hostname or exposure model is materially unclear.

## Implementation checklist
- Add a Caddyfile that uses an explicitly documented placeholder hostname until an actual domain is supplied.
- Reverse-proxy to the correct app service/port in the intended network namespace; do not assume `localhost` means the same thing inside a container.
- Preserve WebSocket upgrade behavior when the app needs it, and configure compression and response headers deliberately without conflicting with application behavior.
- Describe automatic HTTPS prerequisites and the required DNS/network reachability; do not commit certificates or private keys.
- Add `docs/` instructions for local validation, startup, logs, upstream connectivity, and replacing the placeholder with an authorized domain.
- Record config rationale, exact commands, results, and unavailable external checks before submitting.

## Transition and evidence
The exact transition tool is `submit_caddy(summary)`. A successful non-empty call advances to `VERIFY_CADDY`; the tool does not parse the Caddyfile, exercise the proxy, or create evidence. Summarize the configuration and run instructions, and persist evidence such as syntax-validation output, upstream service/port mapping, Compose network relationship, and documentation path. Separate local syntax checks from actual HTTPS validation, which depends on domain, DNS, and network conditions.

## Failure, recovery, and enforcement limits
If Caddy or external DNS is unavailable, state which checks could not run rather than claiming HTTPS works. For 502/connection failures, verify service names, ports, network attachment, and app health before changing proxy behavior. Fix any verifier rejection and retry. Prompt criteria are not automatically enforced by `submit_caddy`; it enforces a non-empty summary and advances state, not syntax, proxy operation, TLS, or documentation completeness.
