---
paths:
  - "**/*.tf"
  - "**/*.tfvars"
  - "**/*.tftest.hcl"
---

# Terraform / OpenTofu rules

* Never manage secret *values* or secret *versions* in Terraform (e.g. `google_secret_manager_secret_version`), not even unusable placeholders. Terraform creates the secret container; humans add every version. A version in state is recreated by the next apply after a human disables or destroys it, and the recreated one becomes `latest`.
* More generally: never create a resource that a human is expected to disable, delete or replace out of band. If a human owns an object's lifecycle, it must not be in state.
* If a dependent resource (e.g. a Cloud Run service reading a secret) cannot be created until a human has acted, document that the first apply fails there and is re-run, rather than papering over it with a placeholder.
