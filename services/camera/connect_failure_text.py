"""Why a ZWO camera connect failed, in one sentence fit for the user.

``CameraConnection.connect`` used to log the cause and return a bare False, so
the app bar, the Discord alert and telemetry all said "Failed to connect to
camera" whatever had happened (issue #211). The SDK's own text is kept in
brackets so reports still group by it.
"""
from .camera_utils import SDKTimeoutError

_REPLUG = "unplug and replug the camera, or restart PFR Sentinel"

# zwoasi error text (lower case) → what it means at connect time.
_KNOWN = (
    ("invalid id", "The camera was detected but would not open. Another program "
                   "may be using it, or it is still starting up"),
    ("invalid index", "The camera was detected but would not open. Another program "
                      "may be using it, or it is still starting up"),
    ("camera removed", "The camera was unplugged or lost power while connecting"),
    ("camera closed", "The camera closed while connecting"),
    ("invalid size", f"The camera opened but refused its frame size; {_REPLUG}"),
    ("general error", "The camera reported an error while opening, "
                      "often USB power or a busy USB port"),
)


def describe_connect_failure(error) -> str:
    """One sentence for a failed open / configure, ending with the SDK's text."""
    raw = str(error).strip() or type(error).__name__
    if isinstance(error, SDKTimeoutError):
        return f"The camera did not answer; {_REPLUG} ({raw})"
    lowered = raw.lower()
    for marker, meaning in _KNOWN:
        if marker in lowered:
            return f"{meaning} ({raw})"
    return f"Could not connect to the camera: {raw}"


def name_mismatch(expected: str, actual: str, index: int) -> str:
    return (f"Expected '{expected}' at index {index} but found '{actual}'. "
            "Click Detect Cameras and select the camera again")


def serial_mismatch(name: str) -> str:
    return (f"A different '{name}' body is connected than the one selected "
            "(serial number does not match)")


def not_found(name: str) -> str:
    return f"Camera '{name}' was not found. Check its USB cable and power"


NO_CAMERAS = "No ZWO cameras detected. Check USB connections."
SDK_INIT_FAILED = "The ZWO SDK could not be loaded; see the log for the folders searched"
