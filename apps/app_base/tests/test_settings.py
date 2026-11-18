"""Guards for the test-mode settings overrides."""

from django.conf import settings
from django.test import SimpleTestCase


class TestMediaIsolationTests(SimpleTestCase):
    def test_media_root_is_outside_the_project(self):
        # Test uploads must land in a throwaway directory, never in the real
        # media/ tree (the test DB rolls back, the filesystem does not).
        self.assertFalse(settings.MEDIA_ROOT.startswith(str(settings.BASE_DIR)))
