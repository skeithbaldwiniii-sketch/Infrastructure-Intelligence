"""Shared dashboard interface components."""

from html import escape


PAGES = (
    ("overview", "/", "Overview"),
    ("history", "/history", "Resources"),
    ("network", "/network", "Network"),
    ("incidents", "/incidents", "Incidents"),
    ("adaptive", "/adaptive", "Adaptive"),
    ("operations", "/operations", "Operations"),
)


def render_navigation(current, *, hours=None):
    if current not in {page[0] for page in PAGES}:
        raise ValueError("Unknown dashboard page")

    if hours is not None and (
        type(hours) is not int or hours not in (1, 6, 24)
    ):
        raise ValueError("Unsupported navigation window")

    links = []

    for key, href, label in PAGES:
        if key in ("history", "network", "incidents"):
            selected_hours = (
                hours if hours is not None
                else 24 if key == "incidents"
                else 1
            )

            href += f"?hours={selected_hours}"

        active = key == current

        style = (
            "display:inline-block;"
            "padding:10px 16px;"
            "border:1px solid #303d4d;"
            "border-radius:6px;"
            "text-decoration:none;"
            + (
                "background:#303d4d;color:#ffffff;"
                if active
                else "background:#19222e;color:#93c5fd;"
            )
        )

        current_attr = (
            ' aria-current="page"' if active else ""
        )

        links.append(
            f'<a href="{escape(href)}"'
            f'{current_attr} style="{style}">'
            f'{escape(label)}</a>'
        )

    return (
        '<nav aria-label="Main dashboard navigation" '
        'style="display:flex;flex-wrap:wrap;'
        'gap:8px;margin:16px 0 24px;">'
        + "".join(links)
        + "</nav>"
    )
