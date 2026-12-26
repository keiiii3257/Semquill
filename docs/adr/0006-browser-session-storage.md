# ADR 0006: Use Supabase SDK-managed browser session storage

- Status: Accepted
- Decision date: 2026-12-25
- Documented: 2026-12-26
- Related specification: Sections 7.1, 7.4, and 13.6

## Context

Semquill requires an authentication architecture that supports the initial React web application and a future native macOS client using the same versioned backend API.

Supabase Auth serves as the identity authority. FastAPI verifies Supabase-issued access tokens rather than implementing an independent authentication or password management system.

## Decision

Use Supabase SDK-managed browser session storage for the MVP.

The frontend will delegate sign-in, sign-out, session persistence, and token refresh to the Supabase SDK. It will send access tokens to FastAPI through the Authorization Bearer header.

FastAPI will verify tokens using trusted Supabase public signing keys and a fixed ES256 algorithm allow-list.

The backend will validate required claims and establish an authenticated user identity from the verified UUID subject.

The browser session implementation is scheduled for the frontend authentication feature. Backend JWT verification is implemented in Release 0.1.

## Alternatives considered

### Backend-for-frontend with HttpOnly cookies

Provides stronger protection against direct JavaScript access to session tokens but introduces additional session management, infrastructure, and browser-specific authentication considerations.

Deferred until the project's security or product requirements justify the additional complexity.

### Custom browser token storage and refresh

Rejected because it duplicates functionality already provided by the Supabase SDK and increases the risk of authentication implementation errors.

## Positive consequences

- Reduced authentication implementation complexity.
- SDK-managed token refresh and session persistence.
- Consistent Bearer-token API for web and native clients.
- No independent password authentication system in FastAPI.

## Negative consequences

- Browser-persisted session information is accessible to JavaScript.
- Successful cross-site scripting (XSS) could compromise access or refresh tokens.
- Offline JWT verification does not immediately detect session revocation before an otherwise valid token expires.
- Cached signing keys introduce a bounded delay in recognizing signing-key changes.

## Required security mitigations

- Enforce a restrictive Content Security Policy on the frontend.
- Render user-provided and extracted document content as escaped text.
- Prohibit unsafe HTML rendering of untrusted content.
- Maintain dependency security checks.
- Never place tokens in URLs, logs, analytics, or error reports.
- Restrict CORS to explicitly configured origins.
- Keep privileged Supabase keys exclusively in trusted backend environments.
- Validate token signatures, issuer, audience, expiration, role, and subject.
- Maintain bounded JWKS caching, refresh limits, and fail-closed verification.
- Use HTTPS for staging and production.

Frontend-specific mitigations must be implemented and verified during frontend development and production-readiness work. This ADR does not imply that they have already been deployed.

## Reconsideration criteria

Reconsider a backend-for-frontend architecture with HttpOnly cookies if sensitive-data requirements, institutional compliance requirements, security incidents, audit findings, or third-party browser integrations justify stronger session isolation.