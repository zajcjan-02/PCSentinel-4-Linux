import uvicorn

from .config import Settings
from .main import create_app
from .network import local_ipv4_addresses


if __name__ == '__main__':
    settings = Settings()
    if not settings.auth_file.exists():
        raise SystemExit('Administrator password missing. Run bash ./setup.sh, then bash ./start.sh.')
    if settings.host == '0.0.0.0':
        print(f'PC SENTINEL · http://127.0.0.1:{settings.port}')
        try:
            for address in local_ipv4_addresses():
                print(f'LAN: http://{address}:{settings.port}')
        except OSError:
            print('LAN: use the IPv4 address shown by ip address.')
    else:
        host = '[::1]' if settings.host == '::' else f'[{settings.host}]' if ':' in settings.host else settings.host
        print(f'PC SENTINEL · http://{host}:{settings.port}')
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, workers=1,
                reload=False, proxy_headers=False, server_header=False, access_log=False)
