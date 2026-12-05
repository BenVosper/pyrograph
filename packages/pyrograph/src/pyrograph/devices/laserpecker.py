"""The LaserPecker adapter — the only place in the application that speaks LP vocabulary.

Everything device-specific is confined here: the ``px`` byte that selects a resolution, the inverted depth,
the work-mode numbers. Above this module a laser is a laser.
"""

from __future__ import annotations

from dataclasses import replace

from laserpecker import models
from laserpecker.imaging import packed
from laserpecker.device import LaserPecker
from laserpecker.protocol import (
    ProtocolError,
    Query,
    WorkMode,
    parse_version,
    print_start,
    query,
)
from laserpecker.transport import MockTransport, TransportError

from ..document import Rect
from laserpecker.gcode import vector_gcode

from ..job import RasterJob, VectorJob
from .base import DeviceProfile, DeviceState, DeviceStatus, LaserOption


def profile_for_model(model: models.Model) -> DeviceProfile:
    """The application's view of a LaserPecker model: its work area, resolutions and capabilities."""
    best = model.best_area_rect()
    return DeviceProfile(
        name=model.name,
        width_mm=model.area_mm[0],
        height_mm=model.area_mm[1],
        dpi_steps=tuple(sorted(model.dpi_px)),
        dpi_presets=tuple((model.dpi_names[dpi], dpi) for dpi in sorted(model.dpi_names)),
        # Only offered where there is a choice: a one-laser machine has nothing to pick.
        lasers=tuple(
            LaserOption(laser.wavelength_nm, f"{laser.wavelength_nm} nm", laser.frequency_khz)
            for laser in model.lasers
        )
        if len(model.lasers) > 1
        else (),
        best_area=Rect(*best) if best else None,
        raster=True,
        # Vector jobs go as G-code files (0x20) where the model runs them; the LP2's own line format
        # (0x40) is not decoded.
        paths=model.gcode_files,
        rotary=True,
        autofocus=True,
        depth_speeds=model.depth_speed_mm_s,
        raster_speed=model.raster_speed,
        dot_dwell_us=model.dot_dwell_us,
    )


LP2 = profile_for_model(models.LP2)
LP5 = profile_for_model(models.LP5)

#: How long to wait for the version reply when working out the model. Short, because a silent port
#: must not hold up opening the connection; the status poll reports it offline right after.
DETECT_TIMEOUT_S = 1.5


def detect_model(driver: LaserPecker) -> tuple[models.Model, int | None]:
    """Ask the device for its firmware version and look the model up.

    Returns the model and the version it reported. A device that does not answer, or reports a version
    no model claims, gets the LP2 — the one the protocol was verified on — and the caller can tell from the
    version (``None``, or one :func:`~laserpecker.models.model_for_version` does not know) why.
    """
    try:
        reply = driver.request(query(Query.VERSION), timeout=DETECT_TIMEOUT_S)
        version = parse_version(reply).sw_version
    except (TransportError, ProtocolError):
        return models.LP2, None
    return models.model_for_version(version) or models.LP2, version


VECTOR_HEADER_DPI = 254.0
"""The resolution a vector job's header is given at (1K): the one every vector job that burnt was sent with."""


def query_name(driver: LaserPecker) -> str:
    """The name the device reports for itself. Short timeout: an LP2 does not answer this one."""
    from laserpecker.protocol import parse_name

    return parse_name(driver.request(query(Query.NAME), timeout=DETECT_TIMEOUT_S)) or ""


#: Shown while the device reports error 1, LDS' "not in a safe state and free mode is off". On an LP5 both
#: an open front guard and an unplugged fan raise it, and it clears as soon as the cause is gone (measured,
#: idle and framing alike). The fan also drops ``cover_conn`` to 0, so the two can be told apart; anything
#: else that might raise it gets the guard's wording, the likelier cause.
UNSAFE = "Not in a safe state — is the guard open?"
UNSAFE_FAN = "Not in a safe state — is the fan plugged in?"
FREE_MODE = "Free mode is on, which PyroGraph does not support"


def blocked_reason(raw, free_mode: bool | None, model: models.Model) -> str:
    """Why a LaserPecker in this status must not engrave, or empty when it may.

    Only for a model whose interlock has been checked (:attr:`~laserpecker.models.Model.safety_interlock`);
    any other gets nothing here, as before this check existed.
    """
    if not model.safety_interlock:
        return ""
    if raw.error == 1:
        return UNSAFE_FAN if raw.cover_conn == 0 else UNSAFE
    return FREE_MODE if free_mode else ""


#: What an LP5 on standby says: nothing sent from here wakes it (stop, alarm off, continue and G-code all
#: tried), only its own button.
ASLEEP = "asleep — wake it with the pause button on the machine"


_STATE = {
    WorkMode.IDLE: DeviceState.IDLE,
    WorkMode.ENGRAVING: DeviceState.RUNNING,
    WorkMode.PREVIEW: DeviceState.RUNNING,
    WorkMode.ERROR: DeviceState.ERROR,
    WorkMode.ASLEEP: DeviceState.ASLEEP,
}


class LaserPeckerDevice:
    """Adapts the ``laserpecker`` driver to :class:`~pyrograph.devices.base.LaserDevice`."""

    def __init__(self, driver: LaserPecker | None = None, model: models.Model | None = None) -> None:
        """Wrap ``driver``. Without ``model``, the device is asked for its firmware version and the model
        follows from that — the work area and resolutions differ between models, and guessing wrong
        shifts every position on the bed."""
        self.driver = driver or LaserPecker()
        self.sw_version: int | None = None
        if model is None:
            model, self.sw_version = detect_model(self.driver)
        self.model = model
        self.profile = profile_for_model(model)
        self.identity = self._read_identity()
        """Which unit this is, for settings that belong to one machine rather than a model: the name it
        reports (an LP5 says ``LP5-CE4B32``), or the model's name where it reports none."""
        self.free_mode = self._read_free_mode() if model.safety_interlock else None
        """Whether the device is in free mode (engraving allowed without the guard). PyroGraph does not
        support it on a model with a checked interlock: while it is on, no job may start. ``None`` if the
        device did not say, or on a model where it is not looked at."""

    def _read_identity(self) -> str:
        try:
            name = query_name(self.driver)
        except (TransportError, ProtocolError):
            name = ""
        return name or self.model.name

    def _read_free_mode(self) -> bool | None:
        try:
            return bool(self.driver.settings(timeout=DETECT_TIMEOUT_S).get("free", 0))
        except (TransportError, ProtocolError):
            return None

    def leave_free_mode(self) -> bool:
        """Switch free mode off, leaving every other setting as it is. True once the device confirms it."""
        self.free_mode = bool(self.driver.set_free_mode(False).get("free", 1))
        return not self.free_mode

    @classmethod
    def mock(cls, sw_version: int | None = None) -> "LaserPeckerDevice":
        """A device that only exists in memory — for development without hardware. An LP2 unless
        ``sw_version`` says otherwise (800 for an LP5)."""
        return cls(LaserPecker(MockTransport(sw_version=sw_version)))

    def status(self) -> DeviceStatus:
        try:
            raw = self.driver.status()
        except TransportError as error:
            return DeviceStatus(DeviceState.OFFLINE, message=str(error))
        blocked = blocked_reason(raw, self.free_mode, self.model)
        if raw.w_state == 4:  # held — the same value the driver's status uses to mean "not finished"
            return DeviceStatus(DeviceState.PAUSED, progress=raw.rate, blocked=blocked, current_pass=raw.print_times)
        state = _STATE.get(raw.mode, DeviceState.IDLE)
        message = raw.error_text if state is DeviceState.ERROR else ASLEEP if state is DeviceState.ASLEEP else ""
        # Status byte 18 is the pass that is burning, from 1 (measured on an LP5 over three passes).
        current_pass = raw.print_times if state is DeviceState.RUNNING else None
        return DeviceStatus(
            state, progress=raw.rate, message=message, blocked=blocked, current_pass=current_pass
        )

    def frame(self, bounds: Rect, power: int = 1) -> None:
        self.driver.preview(bounds.x, bounds.y, bounds.width, bounds.height, power)

    def stop_frame(self) -> None:
        self.driver.preview_stop()

    def run(self, job: RasterJob | VectorJob, name: str = "pyrograph", progress=None) -> None:
        """Upload the job and start engraving. Returns once the device has taken the job."""
        if isinstance(job, VectorJob):
            self._run_vector(job, name, progress)
            return
        px = self.model.dpi_px.get(job.dpi)
        if px is None:
            raise ValueError(
                f"{self.profile.name} cannot engrave at {job.dpi} dpi; "
                f"use one of {', '.join(str(d) for d in self.profile.dpi_steps)}"
            )
        ltype, frequency = self._laser_settings(job.params.laser_nm, job.params.frequency_khz)
        if self.model.packed_rasters:
            # An LP5 burns unpacked rasters wrongly on every other row; packed ones it burns right.
            job = replace(job, raster=packed(job.raster))
        file_id = self.driver.upload_raster(
            job.raster, job.x_mm, job.y_mm, job.dpi, px, name, progress
        )
        self.driver.send(
            print_start(
                file_id=file_id,
                power=job.params.power,
                depth=job.params.depth,
                nx=job.x_px,
                ny=job.y_px,
                times=job.params.passes,
                speed=job.params.speed_mm_s,
                ltype=ltype,
                frequency=frequency,
            )
        )

    def _run_vector(self, job: VectorJob, name: str, progress) -> None:
        """A vector job, the way LDS sends one: a G-code file (``0x20``), then print start.

        The file carries the outlines in device millimetres, ``nx``/``ny`` the bounding box's corner in
        pixels, which is all print start learns of where the job is. Speed and power come from print start
        as for a raster; the file's own ``F`` and ``S`` are overridden.

        The header's box is always given at :data:`VECTOR_HEADER_DPI`, not at the layer's resolution: the
        same job sent with an 8K (1270 dpi) header ran its passes without firing at all (measured on an
        LP5), while every 1K one burnt. A vector layer has no resolution of its own, and the one a layer
        kept from being raster must not decide whether it burns.
        """
        if not self.model.gcode_files:
            raise ValueError(f"{self.profile.name} cannot run vector jobs; switch the layer to raster")
        ltype, frequency = self._laser_settings(job.params.laser_nm, job.params.frequency_khz)
        dpi = VECTOR_HEADER_DPI
        gcode = vector_gcode(([(p.x, p.y) for p in line] for line in job.polylines), depth=job.params.depth)
        box = job.bounds
        file_id = self.driver.upload_gcode(gcode, box.x, box.y, box.width, box.height, dpi, name, progress)
        nx, ny = self.driver.gcode_origin(box.x, box.y, dpi)
        self.driver.send(
            print_start(
                file_id=file_id,
                power=job.params.power,
                depth=job.params.depth,
                nx=nx,
                ny=ny,
                times=job.params.passes,
                speed=job.params.speed_mm_s,
                ltype=ltype,
                frequency=frequency,
            )
        )

    def _laser_settings(self, laser_nm: int, frequency_khz: int) -> tuple[int, int]:
        """The print start's laser type and frequency bytes for a layer, the way LDS fills them in.

        Checked before anything is uploaded: a job must not start on a laser the layer did not ask for.
        A one-laser machine fires its only laser whatever the layer says — an LP2 document drawn before
        lasers could be chosen keeps working. A machine with a choice refuses a wavelength it lacks.
        """
        laser = self.model.laser(laser_nm)
        if laser is None:
            if len(self.model.lasers) > 1:
                have = ", ".join(f"{source.wavelength_nm} nm" for source in self.model.lasers)
                raise ValueError(f"{self.profile.name} has no {laser_nm} nm laser; it has {have}")
            laser = self.model.lasers[0]
        if laser.frequency_khz is None:
            return laser.type, models.DEFAULT_FREQUENCY_KHZ
        low, high = laser.frequency_khz
        if not low <= frequency_khz <= high:
            raise ValueError(f"the {laser.wavelength_nm} nm laser takes {low}–{high} kHz, not {frequency_khz}")
        return laser.type, frequency_khz

    def pause(self) -> None:
        self.driver.pause(True)

    def resume(self) -> None:
        self.driver.pause(False)

    def abort(self) -> None:
        self.driver.abort()

    def close(self) -> None:
        self.driver.close()
