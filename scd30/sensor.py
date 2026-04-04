"""
Sensirion SCD30 CO2, Temperature and Humidity sensor driver.

Communication: I2C, address 0x61
Wiring (sensor -> Raspberry Pi GPIO header):
  VIN -> Pin 1  (3.3V)
  GND -> Pin 6  (GND)
  SDA -> Pin 3  (GPIO2)
  SCL -> Pin 5  (GPIO3)
  RDY -> not connected

Enable I2C on Raspberry Pi OS:
  sudo raspi-config -> Interface Options -> I2C -> Yes
  sudo apt-get install python-smbus
  Then reboot.
"""

import struct
import time

try:
    import smbus
except ImportError:
    raise ImportError("smbus not found. Install with: sudo apt-get install python-smbus")

_I2C_ADDR             = 0x61
_CMD_START_CONTINUOUS = (0x00, 0x10)
_CMD_SET_INTERVAL     = (0x46, 0x00)
_CMD_DATA_READY       = (0x02, 0x02)
_CMD_READ_MEASUREMENT = (0x03, 0x00)


class SCD30Error(Exception):
    pass


class SCD30Data(object):
    __slots__ = ("co2", "temperature", "humidity")

    def __init__(self, co2, temperature, humidity):
        self.co2 = co2
        self.temperature = temperature
        self.humidity = humidity

    def __repr__(self):
        return (
            "SCD30 Reading\n"
            "  CO2         : %.1f ppm\n"
            "  Temperature : %.2f C\n"
            "  Humidity    : %.2f %%RH"
        ) % (self.co2, self.temperature, self.humidity)


class SCD30(object):
    """
    Driver for the Sensirion SCD30 CO2/Temperature/Humidity sensor.

    Args:
        bus_num:  I2C bus number (default 1 on Raspberry Pi)
        interval: Measurement interval in seconds, 2-1800 (default 5)
    """

    def __init__(self, bus_num=1, interval=5):
        try:
            self._bus = smbus.SMBus(bus_num)
        except Exception as exc:
            raise SCD30Error("Cannot open I2C bus %d: %s" % (bus_num, exc))
        self._start(interval)

    def _write(self, cmd, args=None):
        """Write a 2-byte command plus optional argument bytes."""
        data = list(cmd)
        if args:
            data.extend(args)
        # data[0] is the smbus "register" byte, data[1:] are the remaining bytes
        self._bus.write_i2c_block_data(_I2C_ADDR, data[0], data[1:])
        time.sleep(0.005)

    def _read(self, n):
        """
        Read n bytes using individual read_byte calls.
        This avoids the extra register-write that read_i2c_block_data would send,
        which can confuse the SCD30 and corrupt its internal state.
        """
        return [self._bus.read_byte(_I2C_ADDR) for _ in range(n)]

    def _start(self, interval):
        # Start continuous measurement with pressure compensation disabled (0x0000).
        # The argument must include its CRC or the SCD30 rejects the command.
        pressure = [0x00, 0x00]
        self._write(_CMD_START_CONTINUOUS, pressure + [_crc8(pressure)])
        time.sleep(0.1)

        # Set measurement interval
        msb = (interval >> 8) & 0xFF
        lsb = interval & 0xFF
        self._write(_CMD_SET_INTERVAL, [msb, lsb, _crc8([msb, lsb])])
        time.sleep(0.1)

    def data_ready(self):
        """Return True if a fresh measurement is available."""
        self._write(_CMD_DATA_READY)
        raw = self._read(3)
        # Response: high byte, low byte, CRC. Value 1 means data ready.
        return (raw[0] << 8 | raw[1]) == 1

    def read(self):
        """
        Wait for fresh data and return one SCD30Data reading.
        Raises SCD30Error on timeout or CRC failure.
        """
        deadline = time.time() + 15.0
        while not self.data_ready():
            if time.time() > deadline:
                raise SCD30Error("Timeout waiting for SCD30 measurement")
            time.sleep(0.5)

        self._write(_CMD_READ_MEASUREMENT)
        raw = self._read(18)
        return _parse(raw)

    def close(self):
        try:
            self._bus.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _crc8(data):
    """CRC-8, polynomial 0x31, init 0xFF - as specified in SCD30 datasheet."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ 0x31) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


def _parse(raw):
    """Parse 18-byte measurement response into SCD30Data."""
    def to_float(offset):
        msw = [raw[offset],   raw[offset + 1]]
        lsw = [raw[offset + 3], raw[offset + 4]]
        if _crc8(msw) != raw[offset + 2]:
            raise SCD30Error("CRC mismatch at offset %d" % offset)
        if _crc8(lsw) != raw[offset + 5]:
            raise SCD30Error("CRC mismatch at offset %d" % (offset + 3))
        b = bytearray([msw[0], msw[1], lsw[0], lsw[1]])
        return struct.unpack('>f', bytes(b))[0]

    return SCD30Data(
        co2=to_float(0),
        temperature=to_float(6),
        humidity=to_float(12),
    )