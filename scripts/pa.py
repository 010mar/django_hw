import argparse
import os
import sys
import time
import uuid
from pathlib import Path

import requests

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HOST = os.environ.get('PA_HOST', 'www.pythonanywhere.com')
USERNAME = os.environ.get('PA_USERNAME', 'olomar')
DOMAIN = os.environ.get('PA_DOMAIN', f'{USERNAME}.pythonanywhere.com')
APP_DIR = os.environ.get('PA_APP_DIR', f'/home/{USERNAME}/django_hw')
BASE = f'https://{HOST}/api/v0/user/{USERNAME}'


def get_token() -> str:
    token = os.environ.get('PA_API_TOKEN')
    if token:
        return token.strip()
    path = Path.home() / '.pa_api_token'
    if not path.exists():
        raise SystemExit(
            f'Не найден PA_API_TOKEN или файл {path}. '
            'Сохрани токен: Set-Content -NoNewline "$env:USERPROFILE\\.pa_api_token"'
        )
    return path.read_text(encoding='utf-8').strip()


TOKEN = get_token()
HEADERS = {'Authorization': f'Token {TOKEN}'}


def request(method: str, path: str, **kwargs) -> requests.Response:
    response = requests.request(
        method, BASE + path, headers=HEADERS, timeout=120, **kwargs
    )
    response.raise_for_status()
    return response


def list_consoles():
    return request('GET', '/consoles/').json()


def pick_console(console_id=None) -> int:
    consoles = list_consoles()
    if not consoles:
        raise SystemExit(
            'Нет консолей. Открой на PA Consoles → Bash и оставь запущенной.'
        )
    if console_id:
        return int(console_id)
    for console in consoles:
        executable = console.get('executable') or ''
        if 'bash' in executable:
            return int(console['id'])
    return int(consoles[0]['id'])


def read_remote_file(path: str):
    response = requests.get(
        f'{BASE}/files/path{path}', headers=HEADERS, timeout=60
    )
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.content


def delete_remote_file(path: str) -> None:
    requests.delete(f'{BASE}/files/path{path}', headers=HEADERS, timeout=60)


def run_command(command: str, console_id=None, timeout=300) -> int:
    console = pick_console(console_id)
    run_id = uuid.uuid4().hex[:12]
    out_name = f'.pa_agent_out_{run_id}'
    rc_name = f'.pa_agent_rc_{run_id}'
    out_path = f'/home/{USERNAME}/{out_name}'
    rc_path = f'/home/{USERNAME}/{rc_name}'

    script = (
        f'cd {APP_DIR} 2>/dev/null; '
        f'{{ {command}; }} > $HOME/{out_name} 2>&1; '
        f'echo $? > $HOME/{rc_name}; '
        f'echo __PA_DONE_{run_id}__'
    )
    request(
        'POST',
        f'/consoles/{console}/send_input/',
        data={'input': script + '\n'},
    )

    deadline = time.time() + timeout
    while time.time() < deadline:
        content = read_remote_file(rc_path)
        if content is not None:
            break
        time.sleep(2)
    else:
        latest = request(
            'GET', f'/consoles/{console}/get_latest_output/'
        ).json()
        raise SystemExit(
            'Команда не завершилась за отведённое время. '
            f'Последний вывод консоли:\n{latest.get("output", "")}'
        )

    output = read_remote_file(out_path) or b''
    code = int(content.decode('utf-8', 'replace').strip() or '0')
    delete_remote_file(out_path)
    delete_remote_file(rc_path)

    sys.stdout.write(output.decode('utf-8', 'replace'))
    if output and not output.endswith(b'\n'):
        sys.stdout.write('\n')
    sys.stdout.write(f'[exit {code}]\n')
    return code


def reload_webapp() -> None:
    request('POST', f'/webapps/{DOMAIN}/reload/')
    print(f'Reloaded: https://{DOMAIN}')


def main() -> int:
    parser = argparse.ArgumentParser(description='PythonAnywhere helper')
    sub = parser.add_subparsers(dest='action', required=True)

    sub.add_parser('consoles', help='список консолей')

    run_parser = sub.add_parser('run', help='выполнить команду в консоли')
    run_parser.add_argument('command')
    run_parser.add_argument('--console', type=int)
    run_parser.add_argument('--timeout', type=int, default=300)

    deploy_parser = sub.add_parser(
        'deploy', help='git pull + install + migrate + reload'
    )
    deploy_parser.add_argument('--console', type=int)
    deploy_parser.add_argument('--timeout', type=int, default=900)

    sub.add_parser('reload', help='перезагрузить веб-приложение')

    args = parser.parse_args()
    if args.action == 'consoles':
        for console in list_consoles():
            print(
                f"{console['id']}  {console.get('executable')}  "
                f"{console.get('working_directory') or ''}"
            )
        return 0
    if args.action == 'run':
        return run_command(args.command, args.console, args.timeout)
    if args.action == 'deploy':
        return run_command(
            'bash scripts/deploy_pa.sh', args.console, args.timeout
        )
    if args.action == 'reload':
        reload_webapp()
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())
