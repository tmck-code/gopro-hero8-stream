'Exceptions raised by the GoPro BLE control package.'

from __future__ import annotations


class GoProError(Exception):
    'A camera operation failed.'


class CameraNotFound(GoProError):
    'No matching GoPro camera was found.'


class SettingError(GoProError):
    'A setting write or read-back failed.'
