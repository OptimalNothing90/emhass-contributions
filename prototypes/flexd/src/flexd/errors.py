"""Why flexd says no. The transports translate `status`; the text is for the client."""


class Refused(Exception):
    status = 422


class Invalid(Refused, ValueError):
    """What was sent makes no sense."""


class Unknown(Refused, KeyError):
    """No such demand, device, program or need."""

    status = 404

    def __str__(self) -> str:  # KeyError would put it in quotes
        return str(self.args[0])


class NoAnswer(Refused):
    """EMHASS or the forecasts are not there; the same question may work later."""

    status = 503


class Conflict(Refused):
    """It makes sense, but not now or not for this client."""

    status = 409


class ChangedSince(Refused):
    """Somebody else has changed it since this client has read it."""

    status = 412


class NotKept(Refused, OSError):
    """The disk is full or cannot be written, and what a restart would forget is not
    promised."""

    status = 507
