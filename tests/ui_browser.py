"""Optional browser check for measured previews and active-source controls.

Run with a Playwright-equipped Python and an installed WebKit browser.
"""
import json
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from functools import partial
from playwright.sync_api import sync_playwright

PAGE = Path(__file__).resolve().parents[1] / 'workbench/static/index.html'
plate = {'length_mm': 80, 'width_mm': 20, 'thickness_mm': 3, 'hole_count': 0,
         'hole_diameter_mm': 0, 'hole_spacing_mm': 0, 'centers_mm': []}
cup = {'shape': 'cup', 'outer_diameter_mm': 36, 'height_mm': 24,
       'wall_thickness_mm': 2, 'base_thickness_mm': 3}
projects = {
    'plate': {'id': 'plate', 'messages': [], 'revisions': [{'id': 'one', 'measurements': plate}]},
    'cup': {'id': 'cup', 'messages': [], 'revisions': [{'id': 'two', 'measurements': cup}]},
}
server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(PAGE.parent)))
Thread(target=server.serve_forever, daemon=True).start()
with sync_playwright() as playwright:
    browser = playwright.webkit.launch()
    page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True)
    failures = []
    page.on('pageerror', lambda error: failures.append(str(error)))
    runs = {}
    calls = []
    new_rev = {'id': 'three', 'measurements': {'width_mm': 15, 'depth_mm': 10, 'height_mm': 5},
               'preview': {'points': [[0,0,0],[15,0,0],[0,10,0]], 'faces': [[0,1,2]]},
               'checks': [{'name': 'Foot length', 'passed': True, 'target_mm': 15,
                           'measured_mm': 15, 'tolerance_mm': 0.1}],
               'features': [{'label': 'Foot', 'type': 'Part::Box'}]}
    def respond(route):
        path = route.request.url.split('/api/', 1)[-1]
        data = {'session': {'role': 'maker', 'oidc': True}, 'profiles': [{'id': 'sample', 'name': 'Sample profile'}],
                'assistant': {'configured': True}, 'projects': [{'id': key, 'name': key} for key in projects],
                'jobs': [{'id': 'old-job', 'source_name': 'Previous job', 'status': 'ready',
                          'profile_name': 'Sample profile', 'created_at': '2026-01-01T00:00:00Z', 'review': {}}]}
        parts = path.split('/')
        answer = projects.get(parts[1]) if len(parts) == 2 and parts[0] == 'projects' else data.get(path)
        if len(parts) >= 3 and parts[2] == 'runs':
            pid = parts[1]
            if len(parts) == 3:
                calls.append(route.request.post_data_json)
                runs[pid] = {'id': 'run1', 'state': 'working', 'phase': 'building', 'attempt': 1}
                route.fulfill(status=202, json=runs[pid])
            else:
                route.fulfill(body=json.dumps(runs.get(pid)), content_type='application/json')
            return
        if path == 'models/preview':
            answer = {'source_sha256': 'a' * 64, 'measurements': {'width_mm': 36, 'depth_mm': 36, 'height_mm': 24},
                      'preview': {'points': [[0,0,0],[36,0,0],[0,36,0],[0,0,24]], 'faces': [[0,1,2],[0,1,3]]}}
        if answer is None:
            route.fulfill(status=404, json={'error': 'Unavailable'})
        else:
            route.fulfill(json=answer)
    page.route('**/api/**', respond)
    page.goto('http://127.0.0.1:' + str(server.server_port) + '/index.html')
    assert not page.locator('#designHistory').evaluate('(node) => node.open')
    assert not page.locator('#jobHistory').evaluate('(node) => node.open')
    page.locator('#designHistory summary').click()
    page.locator('#projects button').first.wait_for()
    assert page.locator('#reviewCard').is_hidden()
    page.locator('#projects button[data-project="cup"]').click()
    page.get_by_text('Outside diameter', exact=True).wait_for()
    assert 'Floor' in page.locator('#geometry').inner_text()
    page.locator('#designHistory summary').click()
    page.locator('#projects button[data-project="plate"]').click()
    page.get_by_text('Length × width × thickness', exact=True).wait_for(timeout=3000)
    assert page.locator('#reviewCard').is_hidden()
    page.locator('#jobHistory summary').click()
    page.locator('#jobs button[data-job="old-job"]').click()
    assert page.locator('#reviewCard').is_visible()
    assert page.locator('#sourceName').is_hidden()
    assert page.locator('#sliceRevision').is_hidden()
    assert not page.locator('#jobHistory').evaluate('(node) => node.open')
    page.locator('#importTab').click()
    assert page.locator('#reviewCard').is_hidden()
    assert page.locator('#importCard').is_visible()
    assert page.locator('#geometry svg').count() == 0
    page.locator('#model').set_input_files({'name': 'cup.FCStd', 'mimeType': 'application/octet-stream', 'buffer': b'preview fixture'})
    page.locator('#previewImport').click()
    page.get_by_text('Import · cup.FCStd').wait_for()
    assert page.locator('#geometry svg').count() == 1
    assert page.locator('#sliceRevision').is_enabled()
    page.locator('#designHistory summary').click()
    page.locator('#projects button[data-project="plate"]').click()
    page.locator('#message').fill('Add an angled foot')
    page.locator('#sendMessage').click()
    page.get_by_text('Building and inspecting the model', exact=False).wait_for()
    assert calls[0]['revision_id'] == 'one' and calls[0]['request_id']
    page.reload()
    page.get_by_text('Building and inspecting the model', exact=False).wait_for()
    assert page.locator('#sendMessage').is_disabled()
    runs['plate'] = {'id': 'run1', 'state': 'ready', 'revision_id': 'three', 'message': 'Foot ready'}
    projects['plate']['revisions'].append(new_rev)
    page.get_by_text('Revision ready for review.').wait_for()
    page.get_by_text('Foot length', exact=True).wait_for()
    assert page.locator('#geometry svg line').count() == 3
    assert page.locator('#revision').input_value() == 'three'
    page.locator('#message').fill('Revise this foot')
    page.locator('#sendMessage').click()
    page.get_by_text('Building and inspecting the model', exact=False).wait_for()
    runs['plate'] = {'id': 'run1', 'state': 'failed', 'message': 'Cannot measure this edit.'}
    page.get_by_text('Cannot measure this edit.').wait_for()
    assert page.locator('#revision').input_value() == 'three'
    page.locator('#message').fill('Try a separate change')
    page.locator('#sendMessage').click()
    page.get_by_text('Building and inspecting the model', exact=False).wait_for()
    page.locator('#importTab').click()
    runs['plate'] = {'id': 'run1', 'state': 'ready', 'revision_id': 'three'}
    page.wait_for_timeout(1150)
    assert page.locator('#geometry svg').count() == 0
    assert page.locator('#sliceRevision').is_disabled()
    assert not failures, failures
    browser.close()
server.shutdown()
print('DOM preview and source switching passed')
