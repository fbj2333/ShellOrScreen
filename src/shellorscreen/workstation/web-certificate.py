"""Issue a private installation certificate valid on the desktop's simulated date."""
from datetime import datetime, timedelta, timezone
import json
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def issue(desktop_date):
    today = datetime.now(timezone.utc)
    start = min(today, desktop_date) - timedelta(days=1)
    end = max(today, desktop_date) + timedelta(days=3650)
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ShellOrScreen local CA")])
    root_key = ec.generate_private_key(ec.SECP256R1())
    base = x509.CertificateBuilder().issuer_name(root_name).not_valid_before(start).not_valid_after(end)
    root = (base.subject_name(root_name).public_key(root_key.public_key())
            .serial_number(x509.random_serial_number())
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .sign(root_key, hashes.SHA256()))
    names = [f"{app}.172.30.180.2.nip.io" for app in ("mailhub", "teamchat", "formcraft")]
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (base.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name) for name in names]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(root_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    return {"server.key": key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()).decode(),
            "server.crt": leaf.public_bytes(pem).decode(), "root.crt": root.public_bytes(pem).decode()}


if __name__ == "__main__":
    print(json.dumps(issue(datetime.fromisoformat(sys.argv[1]))))
