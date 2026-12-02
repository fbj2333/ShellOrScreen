"""Desktop backend with the frozen catalogue primitives and storage views."""
from ..backends import OSWorldBackend
from .extensions import CatalogueBackendMixin


class CatalogueOSWorldBackend(CatalogueBackendMixin, OSWorldBackend):
    pass
