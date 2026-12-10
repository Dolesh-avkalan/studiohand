# SPDX-License-Identifier: GPL-3.0-or-later
"""Switches the Studiohand add-on on when Blender starts (Blender runs every file in scripts/startup).

Studiohand's setup puts it there, so nobody has to close Blender or open its preferences.
Delete this file to stop it.
"""

import bpy

MODULE = "studiohand_addon"


def _switch_on():
    import addon_utils
    if not addon_utils.check(MODULE)[1]:
        addon_utils.enable(MODULE, default_set=True)


def register():
    if not bpy.app.background:      # a render in the background stays as it is
        bpy.app.timers.register(_switch_on, first_interval=0.5)     # after Blender has loaded its own add-ons


def unregister():
    pass
