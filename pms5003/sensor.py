"""
PMS5003 Particulate Matter Sensor driver.

Communication: UART, 9600 baud, 8N1
Data frame: 32 bytes total

Frame layout (all multi-byte values are big-endian):
  Byte  0-1  : Start bytes 0x42, 0x4D
  Byte  2-3  : Frame length (28 bytes of data + 2 checksum = 30, but field = 28)
  Byte  4-5  : PM1.0  standard particle  [ug/m3]
  Byte  6-7  : PM2.5  standard particle  [ug/m3]
  Byte  8-9  : PM10   standard particle  [ug/m3]
  Byte 10-11 : PM1.0  atmospheric        [ug/m3]
  Byte 12-13 : PM2.5  atmospheric        [ug/m3]
  Byte 14-15 : PM10   atmospheric        [ug/m3]
  Byte 16-17 : Particles >0.3 um per 0.1 L
  Byte 18-19 : Particles >0.5 um per 0.1 L
  Byte 20-21 : Particles >1.0 um per 0.1 L
  Byte 22-23 : Particles >2.5 um per 0.1 L
  Byte 24-25 : Particles >5.0 um per 0.1 L
  Byte 26-27 : Particles >10  um per 0.1 L
  Byte 28-29 : Reserved
  Byte 30-31 : Checksum (sum of all preceding bytes)
"""

import struct
import serial


FRAME_MAGIC = b"\x42\x4d"
FRAME_LENGTH = 32


class PMS5003Error(Exception):
    pass


class PMS5003Data(object):
    """All data fields returned by a single PMS5003 measurement frame."""

    __slots__ = (
        # Standard (CF=1) concentrations - for factory calibration / indoor use
        "pm1_0_std",
        "pm2_5_std",
        "pm10_std",
        # Atmospheric environment concentrations - for real-world outdoor monitoring
        "pm1_0_atm",
        "pm2_5_atm",
        "pm10_atm",
        # Particle counts per 0.1 L of air
        "particles_0_3um",
        "particles_0_5um",
        "particles_1_0um",
        "particles_2_5um",
        "particles_5_0um",
        "particles_10um",
    )

    def __init__(
        self,
        pm1_0_std, pm2_5_std, pm10_std,
        pm1_0_atm, pm2_5_atm, pm10_atm,
        particles_0_3um, particles_0_5um, particles_1_0um,
        particles_2_5um, particles_5_0um, particles_10um,
    ):
        self.pm1_0_std = pm1_0_std
        self.pm2_5_std = pm2_5_std
        self.pm10_std = pm10_std
        self.pm1_0_atm = pm1_0_atm
        self.pm2_5_atm = pm2_5_atm
        self.pm10_atm = pm10_atm
        self.particles_0_3um = particles_0_3um
        self.particles_0_5um = particles_0_5um
        self.particles_1_0um = particles_1_0um
        self.particles_2_5um = particles_2_5um
        self.particles_5_0um = particles_5_0um
        self.particles_10um = particles_10um

    def __repr__(self):
        lines = [
            "PMS5003 Reading",
            "--- Concentration (standard, CF=1) ---",
            "  PM1.0 : %5d ug/m3" % self.pm1_0_std,
            "  PM2.5 : %5d ug/m3" % self.pm2_5_std,
            "  PM10  : %5d ug/m3" % self.pm10_std,
            "--- Concentration (atmospheric) ------",
            "  PM1.0 : %5d ug/m3" % self.pm1_0_atm,
            "  PM2.5 : %5d ug/m3" % self.pm2_5_atm,
            "  PM10  : %5d ug/m3" % self.pm10_atm,
            "--- Particle counts per 0.1 L --------",
            "  >0.3 um : %d" % self.particles_0_3um,
            "  >0.5 um : %d" % self.particles_0_5um,
            "  >1.0 um : %d" % self.particles_1_0um,
            "  >2.5 um : %d" % self.particles_2_5um,
            "  >5.0 um : %d" % self.particles_5_0um,
            "  >10  um : %d" % self.particles_10um,
        ]
        return "\n".join(lines)


class PMS5003(object):
    """
    Driver for the PMS5003 particulate matter sensor.

    Args:
        port:     Serial port, e.g. '/dev/ttyAMA0' or '/dev/ttyS0'
        baudrate: UART baud rate (default 9600)
        timeout:  Read timeout in seconds (default 2)
    """

    def __init__(self, port="/dev/ttyAMA0", baudrate=9600, timeout=2.0):
        self._serial = serial.Serial(port, baudrate=baudrate, timeout=timeout)

    def read(self):
        """
        Read one measurement frame from the sensor.

        Raises PMS5003Error on framing or checksum errors.
        """
        raw = self._read_frame()
        return self._parse_frame(raw)

    def close(self):
        if self._serial.is_open:
            self._serial.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _read_frame(self):
        """Scan the byte stream until a valid 32-byte frame is found."""
        while True:
            # Synchronise: wait for the first start byte
            byte = self._serial.read(1)
            if not byte:
                raise PMS5003Error("Timeout waiting for data from sensor")
            if byte != b"\x42":
                continue

            # Read the second start byte
            byte2 = self._serial.read(1)
            if not byte2:
                raise PMS5003Error("Timeout reading second start byte")
            if byte2 != b"\x4d":
                continue  # false alarm, keep searching

            # Read the remaining 30 bytes
            rest = self._serial.read(30)
            if len(rest) < 30:
                raise PMS5003Error(
                    "Short frame: expected 30 more bytes, got %d" % len(rest)
                )

            frame = FRAME_MAGIC + rest
            return frame

    @staticmethod
    def _parse_frame(frame):
        """Unpack and validate a 32-byte frame."""
        if len(frame) != FRAME_LENGTH:
            raise PMS5003Error("Invalid frame length: %d" % len(frame))

        # Checksum covers bytes 0..29
        checksum_calc = sum(bytearray(frame[:30]))
        checksum_recv = (ord(frame[30]) << 8) | ord(frame[31])
        if checksum_calc != checksum_recv:
            raise PMS5003Error(
                "Checksum mismatch: calculated %d, received %d" % (checksum_calc, checksum_recv)
            )

        # Unpack 13 big-endian unsigned shorts starting at byte 4
        # (skip 2 magic + 2 frame-length bytes)
        values = struct.unpack_from(">13H", frame, offset=4)

        return PMS5003Data(
            pm1_0_std=values[0],
            pm2_5_std=values[1],
            pm10_std=values[2],
            pm1_0_atm=values[3],
            pm2_5_atm=values[4],
            pm10_atm=values[5],
            particles_0_3um=values[6],
            particles_0_5um=values[7],
            particles_1_0um=values[8],
            particles_2_5um=values[9],
            particles_5_0um=values[10],
            particles_10um=values[11],
            # values[12] is the reserved field - not exposed
        )