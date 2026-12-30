"""Video Studio."""
__version__ = "1.3.4"


def _native_tls() -> None:
    """Check HTTPS certificates the way the browser does: through the operating
    system (on Windows the certificate store, which fetches missing roots on
    demand and holds company / antivirus roots). Python's own check misses
    those on many Windows machines: CERTIFICATE_VERIFY_FAILED."""
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass


_native_tls()
