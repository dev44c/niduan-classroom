# Security Policy

## Reporting a Vulnerability

Niduan Classroom Control manages classroom workstations with elevated network and desktop control capabilities. We take security vulnerabilities seriously.

**Please do NOT report security vulnerabilities through public GitHub Issues.**

Instead, please report them privately through either of the following channels:

- **GitHub Security Advisories** ("Report a vulnerability" under the repository's **Security** tab);
- Emailing `security@niduan.org` with the subject prefix `[Security]`.

Please include the following details to help us reproduce and resolve the issue promptly:

- Affected component (`server`, `client`, `netguard`, prebuilt native helpers, or `web`);
- Clear reproduction steps or a minimal proof of concept;
- Potential security impact and any suggested remediation.

We aim to acknowledge reports within 72 hours and coordinate a fix prior to public disclosure.

## Deployment Security Best Practices

1. **Change the default administrator password immediately** upon first login (`force_password_change_on_default: true` is enabled by default).
2. **Use strong random secrets** for `secret_key` and `jwt_secret` in `server_config.yaml` (with a matching `secret_key` in `client_config.yaml`). Never commit live configuration files to version control.
3. **Enable TLS/HTTPS** (`ssl_certfile` and `ssl_keyfile`) whenever running across untrusted networks or enabling WebAuthn/Passkey authentication.
4. **Restrict management port exposure** to the teacher and computer-lab VLAN via firewall rules.
