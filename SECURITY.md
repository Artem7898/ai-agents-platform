# Security Policy

English · [Русский](SECURITY_RU.md)

## Reporting a vulnerability

Send suspected vulnerabilities privately to the [project maintainer by email][contact].
Reports can be written in English or Russian. Keep report details out of
public issues, pull requests, and comments while disclosure is coordinated.

### What to include

- The affected component and the exact Git commit or container image digest.
- The relevant configuration, enabled features, and account role.
- The expected and observed behavior and the potential impact.
- A minimal description of the conditions needed to observe the issue and any
  supporting logs or screenshots with sensitive data removed.

Use synthetic data on systems you own or have permission to test. Omit
passwords, tokens, provider keys, and customer data. If reporting an exposed
credential, identify its location and type without copying the value.

Use the private thread for follow-up. Coordinate publication timing and
optional attribution with the maintainer.

## Supported versions

Security fixes are maintained on the default branch, `main`. Deploy a reviewed
build from a specific commit and record the commit SHA and image digest.

## Scope

This policy covers the platform code, packaged runtime, and build and deployment
configuration maintained in this repository.

- Authentication, authorization, workspace isolation, and access to run data.
- Handling of API tokens, provider credentials, and operator-configured endpoints.
- Workflow execution, approvals, worker recovery, and external side effects.
- Dependencies, container images, and CI configuration shipped with the project.

For production configuration, see the [deployment requirements][production]
and [security operations checklist][operations]. Use the local onboarding
pilot and development settings in an isolated development environment.
The [dependency and image checks][checks] describe what CI scans and publishes.

[contact]: mailto:alimpievne@gmail.com
[production]: README.md#production
[operations]: docs/security-operations.md
[checks]: docs/security-dependency-checks.md
