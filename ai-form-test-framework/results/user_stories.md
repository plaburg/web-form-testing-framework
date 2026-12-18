# User stories
_Generated 2026-12-18 12:22:15 (source: rule_based)_

## US-001 - Submit the completed form  [high, untested]
As a visitor with valid details, I want to submit the form and receive a confirmation, so that I know my submission was accepted.

Acceptance criteria:
- A submission with valid values for all fields returns success.
- Invalid submissions return a 4xx validation response, never a 5xx server error.
