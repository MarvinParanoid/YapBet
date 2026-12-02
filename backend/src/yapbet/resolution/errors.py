"""Stream F's domain refusals (api.md §3.3): new codes as subclasses of the M1.2 taxonomy (M1.3 contracts §2.4,
"additive exceptions without a request"). Each carries the exact code and HTTP status of api.md §3.3; nothing is
committed when one is raised."""

from __future__ import annotations

from yapbet.errors import DomainError


class MarketClosed(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    """The market does not accept predictions (status ≠ ``OPEN`` or ``t ≥ close_at``)."""

    code = "MARKET_CLOSED"
    http_status = 409


class ChallengeExpired(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "CHALLENGE_EXPIRED"
    http_status = 409


class DisputeWindowClosed(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "DISPUTE_WINDOW_CLOSED"
    http_status = 409


class TermsChanged(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "TERMS_CHANGED"
    http_status = 409


class AlreadyClaimant(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "ALREADY_CLAIMANT"
    http_status = 409


class CommunityClosed(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "COMMUNITY_CLOSED"
    http_status = 409


class NotEligible(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "NOT_ELIGIBLE"
    http_status = 403


class NotParticipant(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "NOT_PARTICIPANT"
    http_status = 403


class ResolverCannotPredict(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "RESOLVER_CANNOT_PREDICT"
    http_status = 403


class OtherSide(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "OTHER_SIDE"
    http_status = 422


class BelowMinStake(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "BELOW_MIN_STAKE"
    http_status = 422


class OverStakeCap(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "OVER_STAKE_CAP"
    http_status = 422


class TooSmall(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "TOO_SMALL"
    http_status = 422


class PolicyDisallows(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "POLICY_DISALLOWS"
    http_status = 422


class CommunityTooSmall(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    code = "COMMUNITY_TOO_SMALL"
    http_status = 422
