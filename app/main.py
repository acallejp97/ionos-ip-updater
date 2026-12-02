import ipaddress
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.error import HTTPError
from urllib.request import Request
from urllib.request import urlopen

LOGGER = logging.getLogger(__name__)
IP_SERVICES = (
    "https://api.ipify.org",
    "https://ipv4.icanhazip.com",
    "https://checkip.amazonaws.com",
)
IONOS_DYNDNS_URL = "https://api.hosting.ionos.com/dns/v1/dyndns"


class StaleUpdateUrlError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    ionos_user: str
    ionos_password: str
    domains: tuple[str, ...]
    update_interval: int
    domain_delay: int
    cache_file: Path
    update_urls_file: Path


def load_settings(environ: Mapping[str, str] = os.environ) -> Settings:
    ionos_user = environ.get("IONOS_USER", "").strip()
    ionos_password = environ.get("IONOS_PASS", "").strip()
    domains = tuple(domain.strip() for domain in environ.get("IONOS_DOMAINS", "").split(",") if domain.strip())

    if not ionos_user or not ionos_password:
        raise ValueError("IONOS_USER and IONOS_PASS must be set")
    if not domains:
        raise ValueError("IONOS_DOMAINS must contain at least one domain")

    update_interval = int(environ.get("UPDATE_INTERVAL_SECONDS", "300"))
    domain_delay = int(environ.get("DOMAIN_DELAY_SECONDS", "60"))
    if update_interval <= 0 or domain_delay < 0:
        raise ValueError("UPDATE_INTERVAL_SECONDS must be positive and DOMAIN_DELAY_SECONDS cannot be negative")

    return Settings(
        ionos_user=ionos_user,
        ionos_password=ionos_password,
        domains=domains,
        update_interval=update_interval,
        domain_delay=domain_delay,
        cache_file=Path(environ.get("IP_CACHE_FILE", "/data/ip_ionos_cached")),
        update_urls_file=Path(environ.get("DYNDNS_UPDATE_URLS_FILE", "/data/dyndns_update_urls.json")),
    )


def get_public_ip() -> str:
    for service in IP_SERVICES:
        try:
            with urlopen(service, timeout=5) as response:
                address = ipaddress.IPv4Address(response.read().decode().strip())
            return str(address)
        except (OSError, UnicodeDecodeError, ValueError):
            LOGGER.warning("Could not retrieve a valid IPv4 address from %s", service)

    raise RuntimeError("Could not retrieve the public IPv4 address from any configured service")


def activate_domain(domain: str, ionos_user: str, ionos_password: str) -> str:
    wildcard = f"*.{domain}"
    payload = json.dumps({"domains": [domain, wildcard]}).encode()
    request = Request(
        IONOS_DYNDNS_URL,
        data=payload,
        headers={
            "X-API-Key": f"{ionos_user}.{ionos_password}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    with urlopen(request, timeout=10) as response:
        activation = json.loads(response.read())

    if not isinstance(activation, dict):
        raise RuntimeError(f"IONOS returned an invalid DynDNS activation response for {domain}")

    update_url = activation.get("updateUrl")
    bulk_id = activation.get("bulkId")
    if isinstance(update_url, str) and update_url:
        return update_url
    elif bulk_id:
        raise RuntimeError(
            f"IONOS already has DynDNS activated for {domain} (bulkId: {bulk_id}) "
            "but returned no updateUrl. A previously saved update URL is required."
        )

    raise RuntimeError(f"IONOS did not return an update URL for {domain}")


def update_domain(domain: str, update_url: str) -> None:
    LOGGER.info("Updating DynDNS for %s", domain)
    try:
        with urlopen(update_url, timeout=10):
            pass
    except HTTPError as error:
        if error.code in {401, 403, 404}:
            raise StaleUpdateUrlError(f"IONOS rejected the saved update URL (HTTP {error.code})") from None
        raise RuntimeError(f"IONOS DynDNS update failed (HTTP {error.code})") from None
    except OSError:
        raise RuntimeError("IONOS DynDNS update request failed") from None
    LOGGER.info("DynDNS updated for %s", domain)


def load_update_urls(path: Path) -> dict[str, str]:
    try:
        update_urls = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as error:
        raise RuntimeError("Saved IONOS update URL file is invalid; remove it to re-register DynDNS") from error

    if not isinstance(update_urls, dict) or not all(
        isinstance(domain, str) and isinstance(update_url, str) and update_url
        for domain, update_url in update_urls.items()
    ):
        raise RuntimeError("Saved IONOS update URL file has an invalid format")

    return update_urls


def save_update_urls(path: Path, update_urls: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.tmp")
    file_descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(file_descriptor, 0o600)
    with os.fdopen(file_descriptor, "w") as update_urls_file:
        json.dump(update_urls, update_urls_file)
        update_urls_file.write("\n")
    os.replace(temporary_path, path)


def update_once(settings: Settings) -> None:
    current_ip = get_public_ip()
    try:
        last_ip = settings.cache_file.read_text().strip()
    except FileNotFoundError:
        last_ip = None
    update_urls = load_update_urls(settings.update_urls_file)
    ip_changed = current_ip != last_ip

    if not ip_changed and all(domain in update_urls for domain in settings.domains):
        LOGGER.info("IP has not changed (%s)", current_ip)
        return

    if ip_changed:
        LOGGER.info("Public IP changed to %s", current_ip)
    for index, domain in enumerate(settings.domains):
        LOGGER.info("Processing domain %s", domain)
        update_url = update_urls.get(domain)
        newly_activated = update_url is None
        if update_url is None:
            update_url = activate_domain(domain, settings.ionos_user, settings.ionos_password)
            update_urls[domain] = update_url
            save_update_urls(settings.update_urls_file, update_urls)

        if ip_changed or newly_activated:
            try:
                update_domain(domain, update_url)
            except StaleUpdateUrlError:
                del update_urls[domain]
                save_update_urls(settings.update_urls_file, update_urls)
                raise

        if index < len(settings.domains) - 1 and settings.domain_delay:
            time.sleep(settings.domain_delay)

    settings.cache_file.parent.mkdir(parents=True, exist_ok=True)
    settings.cache_file.write_text(f"{current_ip}\n")
    LOGGER.info("DynDNS update completed")


def run_forever(settings: Settings) -> None:
    next_run = time.monotonic()
    while True:
        try:
            update_once(settings)
        except (OSError, RuntimeError, ValueError):
            LOGGER.exception("IP update failed")

        next_run += settings.update_interval
        delay = next_run - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_run = time.monotonic()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_forever(load_settings())


if __name__ == "__main__":
    main()