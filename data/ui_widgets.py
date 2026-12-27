"""Shared safeguards for application controls and event polling."""


def cancel_timers_on_destroy(widget, owner, *attributes):
    """Cancel callbacks even if the parent window closes a tool directly."""
    def cancel(event):
        if event.widget is widget:
            for attribute in attributes:
                pending = getattr(owner, attribute, None)
                if pending is not None:
                    widget.after_cancel(pending)
                    setattr(owner, attribute, None)

    widget.bind("<Destroy>", cancel, add="+")


def schedule_poll(owner, attribute, delay, callback, *, widget=None):
    """Keep a single pending timer even if the UI also polls immediately."""
    widget = owner.root if widget is None else widget
    pending = getattr(owner, attribute, None)
    if pending is not None:
        widget.after_cancel(pending)

    def tick():
        setattr(owner, attribute, None)
        callback()

    setattr(owner, attribute, widget.after(delay, tick))


def disable_scroll_changes(widget):
    """Keep keyboard/click bindings, but let wheel events reach page scrolling."""
    original = widget.winfo_class()
    protected = f'NoWheelChanges.{original}'
    if not widget.bind_class(protected):
        for sequence in widget.bind_class(original):
            if any(part in sequence for part in ('MouseWheel', 'TouchpadScroll', 'Button-4', 'Button-5')):
                continue
            widget.bind_class(protected, sequence, widget.bind_class(original, sequence))
    widget.bindtags(tuple(protected if tag == original else tag for tag in widget.bindtags()))
