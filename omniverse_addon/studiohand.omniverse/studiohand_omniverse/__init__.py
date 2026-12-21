# SPDX-License-Identifier: GPL-3.0-or-later
"""Kit extension entry point. All scene access happens on Kit's update thread."""
import carb
import omni.ext
import omni.kit.app
import omni.usd

from .bridge import Bridge
from .stage import StageAPI


class Extension(omni.ext.IExt):
    def on_startup(self, ext_id):
        self.bridge = Bridge(StageAPI(lambda: omni.usd.get_context().get_stage()))
        self.subscription = None
        try:
            self.subscription = omni.kit.app.get_app().get_update_event_stream().create_subscription_to_pop(
                self.bridge.update, name="Studiohand Omniverse Bridge")
            self.bridge.start()
            carb.log_info("Studiohand Omniverse Bridge ready (local only)")
        except Exception:
            self.subscription = None
            self.bridge.stop()
            carb.log_error("Studiohand Omniverse Bridge could not start; check the local port and configuration folder")
            raise

    def on_shutdown(self):
        self.subscription = None
        if getattr(self, "bridge", None):
            self.bridge.stop()
            self.bridge = None
