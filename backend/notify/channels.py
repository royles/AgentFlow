"""One way to send to each channel."""

from backend.notify import email, slack, sms


def send_text(channel: str, address: str, text: str, options: dict | None = None) -> None:
    if channel == "email":
        email.send_text(address, text)
    elif channel == "slack":
        slack.send_text(address, text, options)
    elif channel == "sms":
        sms.send_text(address, text, options)
    else:
        raise ValueError("That channel cannot send messages.")


def send_request(channel: str, address: str, items: list[dict], group_id: str, options: dict | None = None) -> str:
    if channel == "email":
        return email.send_request(address, items, group_id)
    if channel == "slack":
        return slack.send_request(address, items, group_id)
    if channel == "sms":
        return sms.send_request(address, items, group_id, options)
    raise ValueError("That channel cannot send requests.")
