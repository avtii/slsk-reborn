"""Settings for every test."""
import os

# Quitting the app in the middle of an animation (the tab underline sliding) stops the animator, and
# Textual's Pilot.press() then waits for that animation forever. Must be set before textual is imported.
os.environ["TEXTUAL_ANIMATIONS"] = "none"
