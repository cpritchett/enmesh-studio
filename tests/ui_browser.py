"""Optional browser check for measured previews and active-source controls.

Run with a Playwright-equipped Python and an installed WebKit browser.
"""
import base64
import json
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from functools import partial
from playwright.sync_api import expect, sync_playwright

PAGE = Path(__file__).resolve().parents[1] / 'workbench/static/index.html'
plate = {'length_mm': 80, 'width_mm': 20, 'thickness_mm': 3, 'hole_count': 0,
         'hole_diameter_mm': 0, 'hole_spacing_mm': 0, 'centers_mm': []}
cup = {'shape': 'cup', 'outer_diameter_mm': 36, 'height_mm': 24,
       'wall_thickness_mm': 2, 'base_thickness_mm': 3}
projects = {
    'plate': {'id': 'plate', 'messages': [], 'revisions': [{'id': 'one', 'measurements': plate}]},
    'cup': {'id': 'cup', 'messages': [], 'revisions': [{'id': 'two', 'measurements': cup}]},
    'visual': {'id': 'visual', 'messages': [], 'revisions': [{
        'id': 'image', 'visual_review_sha256': 'a' * 64,
        'measurements': {'width_mm': 30, 'depth_mm': 20, 'height_mm': 10},
        'preview': {'points': [[0,0,0],[30,0,0],[0,20,0]], 'faces': [[0,1,2]]}}]},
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
    library_calls = []
    slice_calls = []
    slice_status = 'queued'
    session_role = ['maker']
    desktop_status = {'id': 'edit', 'state': 'open', 'revision_id': None}
    cad_backend = ['local']
    saved_profiles = [{'id': 'sample', 'name': 'Sample profile', 'source': 'legacy'},
                      {'id': 'long', 'name': 'A long profile name for narrow screens', 'source': 'legacy'}]
    default_profile = ['sample']
    created_profiles = []
    new_rev = {'id': 'three', 'measurements': {'width_mm': 15, 'depth_mm': 10, 'height_mm': 5},
               'preview': {'points': [[0,0,0],[15,0,0],[0,10,0]], 'faces': [[0,1,2]]},
               'checks': [{'name': 'Foot length', 'passed': True, 'target_mm': 15,
                           'measured_mm': 15, 'tolerance_mm': 0.1}],
               'features': [{'label': 'Foot', 'type': 'Part::Box'}]}
    def respond(route):
        path = route.request.url.split('/api/', 1)[-1]
        if path.endswith('/visual-review'):
            route.fulfill(content_type='image/png', body=base64.b64decode(
                'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9R1ZsAAAAASUVORK5CYII='))
            return
        slice_job = {'id': 'new-job', 'source_name': 'Revised guide', 'status': slice_status,
                      'profile_name': 'Sample profile', 'created_at': '2026-01-01T00:00:00Z',
                      'source_revision': {'revision_id': 'changed'},
                      'review': {'source': {'sha256': 'b' * 64},
                                 'artifact': {'sha256': 'c' * 64, 'size': 100}, 'review': {}}}
        data = {'session': {'role': session_role[0], 'oidc': True, 'desktop': 'https://desktop.example', 'printbuddy': True},
                'profiles': [{'id': 'sample', 'name': 'Sample profile'},
                             {'id': 'long', 'name': 'A long profile name for narrow screens'}],
                'assistant': {'configured': True}, 'projects': [{'id': key, 'name': key} for key in projects],
                'jobs': ([slice_job] if slice_calls else []) +
                        [{'id': 'old-job', 'source_name': 'Previous job', 'status': 'ready',
                          'profile_name': 'Sample profile', 'created_at': '2026-01-01T00:00:00Z', 'review': {}}]}
        if path == 'jobs/new-job/printbuddy':
            assert route.request.method == 'POST'
            library_calls.append(path)
            if len(library_calls) % 2:
                route.fulfill(status=502, json={'error': 'Library unavailable'})
            else:
                route.fulfill(json={'id': 42, 'url': 'https://library.example/gcode-viewer?library_file=42'})
            return
        if path == 'settings/profiles':
            if route.request.method == 'POST':
                item = route.request.post_data_json
                created_profiles.append(item)
                identifier = 'saved-' + str(len(saved_profiles))
                saved_profiles.append({'id': identifier, 'name': item['name'],
                                       'source': 'custom' if isinstance(item['machine'], dict) else 'OrcaSlicer',
                                       'selections': {kind: value if isinstance(value, str) else 'custom'
                                                      for kind, value in item.items()
                                                      if kind in ('machine', 'process', 'filament')}})
                if item['default']:
                    default_profile[0] = identifier
                route.fulfill(status=201, json={'id': identifier})
            else:
                route.fulfill(json={'profiles': saved_profiles, 'default_id': default_profile[0],
                                    'catalog_available': True})
            return
        if path == 'settings/profiles/default':
            default_profile[0] = route.request.post_data_json['id']
            route.fulfill(json={'id': default_profile[0]})
            return
        if path == 'settings/presets':
            route.fulfill(json={'machines': ['Example 0.4 nozzle', 'Another 0.4 nozzle']})
            return
        if path.startswith('settings/presets?machine='):
            route.fulfill(json={'processes': ['0.20mm Standard'],
                                'filaments': ['Generic PLA'],
                                'default_process': '0.20mm Standard',
                                'default_filament': 'Generic PLA'})
            return
        if path == 'settings/cad':
            if route.request.method == 'POST':
                cad_backend[0] = route.request.post_data_json['backend']
            route.fulfill(json={'backend': cad_backend[0], 'hosted_configured': True})
            return
        if path == 'projects/cup/revisions/two/desktop' or path == 'desktop-sessions/edit':
            route.fulfill(json=desktop_status)
            return
        parts = path.split('/')
        if path == 'projects' and route.request.method == 'POST':
            projects['fresh'] = {'id': 'fresh', 'messages': [], 'revisions': []}
            route.fulfill(status=201, json=projects['fresh'])
            return
        if len(parts) == 5 and parts[0] == 'projects' and parts[2] == 'revisions' and parts[4] == 'slice':
            slice_calls.append((parts[1], parts[3], route.request.post_data_json))
            route.fulfill(status=202, json={**slice_job, 'status': 'queued', 'review': None})
            return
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
    page.get_by_role('button', name='Settings', exact=True).click()
    dialog = page.get_by_role('dialog')
    expect(dialog).to_be_visible()
    dialog.get_by_role('button', name='Add profile').click()
    dialog.locator('#newProfileName').fill('Workshop PLA')
    dialog.locator('#orcaMachine').fill('Example 0.4 nozzle')
    dialog.locator('#orcaMachine').dispatch_event('change')
    expect(dialog.locator('#orcaProcess')).to_be_enabled()
    dialog.locator('#defaultProfile').check()
    dialog.get_by_role('button', name='Save profile').click()
    expect(dialog.locator('#savedProfiles')).to_contain_text('Workshop PLA')
    expect(dialog.locator('#savedProfiles')).to_contain_text('0.20mm Standard')
    expect(page.locator('#profile')).to_have_value('saved-2')
    dialog.get_by_role('button', name='Add profile').click()
    dialog.locator('#orcaMachine').fill('Example 0.4 nozzle')
    dialog.locator('#orcaMachine').dispatch_event('change')
    expect(dialog.locator('#orcaProcess')).to_be_enabled()
    dialog.get_by_role('button', name='Cancel').click()
    dialog.get_by_role('button', name='Add profile').click()
    assert dialog.locator('#orcaMachine').input_value() == ''
    assert dialog.locator('#orcaProcess').is_disabled()
    dialog.get_by_role('button', name='Cancel').click()
    dialog.get_by_role('button', name='Add profile').click()
    dialog.get_by_role('button', name='Import my presets').click()
    dialog.locator('#newProfileName').fill('Imported')
    for kind in ('Machine', 'Process', 'Filament'):
        dialog.locator('#import' + kind).set_input_files({
            'name': kind.lower() + '.json', 'mimeType': 'application/json',
            'buffer': json.dumps({'name': kind.lower(), 'type': kind.lower()}).encode()})
    dialog.get_by_role('button', name='Save profile').click()
    expect(dialog.locator('#savedProfiles')).to_contain_text('Imported')
    dialog.get_by_role('button', name='Add profile').click()
    dialog.get_by_role('button', name='Import my presets').click()
    dialog.locator('#newProfileName').fill('Mixed')
    dialog.locator('#orcaMachine').fill('Example 0.4 nozzle')
    dialog.locator('#orcaMachine').dispatch_event('change')
    expect(dialog.locator('#orcaProcess')).to_be_enabled()
    dialog.locator('#importFilament').set_input_files({
        'name': 'custom-filament.json', 'mimeType': 'application/json',
        'buffer': json.dumps({'name': 'Custom filament', 'type': 'filament'}).encode()})
    dialog.get_by_role('button', name='Save profile').click()
    expect(dialog.locator('#savedProfiles')).to_contain_text('Mixed')
    dialog.get_by_role('button', name='Add profile').click()
    dialog.get_by_role('button', name='Import my presets').click()
    dialog.locator('#newProfileName').fill('Derived machine')
    dialog.locator('#orcaMachine').fill('Example 0.4 nozzle')
    dialog.locator('#orcaMachine').dispatch_event('change')
    expect(dialog.locator('#orcaProcess')).to_be_enabled()
    dialog.locator('#importMachine').set_input_files({
        'name': 'derived-machine.json', 'mimeType': 'application/json',
        'buffer': json.dumps({'name': 'Derived machine', 'type': 'machine',
                              'inherits': 'Example 0.4 nozzle'}).encode()})
    dialog.get_by_role('button', name='Save profile').click()
    expect(dialog.locator('#savedProfiles')).to_contain_text('Derived machine')
    assert isinstance(created_profiles[-1]['machine'], dict)
    assert created_profiles[-1]['process'] == '0.20mm Standard'
    assert created_profiles[-1]['filament'] == 'Generic PLA'
    dialog.get_by_role('tab', name='CAD connection').click()
    dialog.get_by_label('Connection for new revisions').select_option('hosted')
    dialog.get_by_role('button', name='Test and save').click()
    expect(dialog.locator('#cadStatus')).to_have_text('Connection tested and saved.')
    assert cad_backend[0] == 'hosted'
    dialog.get_by_role('button', name='Close settings').click()
    assert not page.locator('#designHistory').evaluate('(node) => node.open')
    assert not page.locator('#jobHistory').evaluate('(node) => node.open')
    page.locator('#designHistory summary').click()
    page.locator('#projects button').first.wait_for()
    page.locator('#projects button[data-project="visual"]').click()
    expect(page.locator('#geometry img.visual-review')).to_be_visible()
    expect(page.locator('#viewAngle')).to_have_value('review')
    page.locator('#viewAngle').select_option('iso')
    expect(page.locator('#geometry svg')).to_be_visible()
    page.locator('#designHistory summary').click()
    assert page.locator('#reviewCard').is_hidden()
    page.locator('#projects button[data-project="cup"]').click()
    page.get_by_text('Outside diameter', exact=True).wait_for()
    assert 'Floor' in page.locator('#measurements').inner_text()
    page.locator('#designHistory summary').click()
    page.locator('#projects button[data-project="plate"]').click()
    page.get_by_text('Length × width × thickness', exact=True).wait_for(timeout=3000)
    assert page.locator('#reviewCard').is_hidden()
    page.locator('#jobHistory summary').click()
    page.locator('#jobs button[data-job="old-job"]').click()
    assert page.locator('#reviewCard').is_visible()
    assert page.locator('.preview-card').is_hidden()
    assert page.locator('#sliceRevision').is_hidden()
    assert not page.locator('#jobHistory').evaluate('(node) => node.open')
    page.locator('#importTab').click()
    assert page.locator('#reviewCard').is_hidden()
    assert page.locator('#importCard').is_visible()
    assert page.locator('#geometry svg').count() == 0
    page.locator('#model').set_input_files({'name': 'cup.FCStd', 'mimeType': 'application/octet-stream', 'buffer': b'preview fixture'})
    assert page.locator('#importCard').is_visible()
    assert page.locator('#assistantCard').is_hidden()
    page.locator('#previewImport').click()
    page.locator('#sourceName').get_by_text('Import · cup.FCStd').wait_for()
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
    page.locator('#revisionDetails').evaluate('(node) => node.open = true')
    page.get_by_text('Foot length', exact=True).wait_for()
    assert page.locator('#geometry svg line').count() == 3
    assert page.locator('#revision').input_value() == 'three'
    page.locator('#message').fill('Revise this foot')
    page.locator('#sendMessage').click()
    page.get_by_text('Building and inspecting the model', exact=False).wait_for()
    runs['plate'] = {'id': 'run1', 'state': 'failed', 'message': 'Cannot measure this edit.'}
    expect(page.locator('#previewStatus')).to_have_text('Preview failed. Cannot measure this edit.')
    expect(page.locator('#geometry svg')).to_be_visible()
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
    for width, height in [(1440, 900), (390, 844)]:
        runs.clear()
        projects.pop('fresh', None)
        screen = browser.new_page(viewport={'width': width, 'height': height}, is_mobile=width < 600)
        errors = []
        screen.on('pageerror', lambda error: errors.append(str(error)))
        screen.route('**/api/**', respond)
        screen.goto('http://127.0.0.1:' + str(server.server_port) + '/index.html')
        screen.locator('#newProject').click()
        screen.locator('#message').fill('Make a guide with a through bore')
        screen.locator('#sendMessage').click()
        screen.get_by_text('Building and inspecting the model', exact=False).wait_for()
        progress = screen.locator('.preview-card #previewStatus')
        expect(progress).to_be_in_viewport()
        expect(progress).to_contain_text('attempt 1')
        runs['fresh'].update(phase='repairing', attempt=2)
        expect(progress).to_contain_text('Revising the build · attempt 2')
        assert calls[-1]['revision_id'] is None
        projects['fresh']['revisions'].append({**new_rev, 'id': 'base'})
        runs['fresh'] = {'id': 'run1', 'state': 'ready', 'revision_id': 'base'}
        screen.get_by_text('Revision ready for review.').wait_for()
        expect(progress).to_be_hidden()
        assert screen.locator('#revision').input_value() == 'base'
        assert screen.locator('#geometry svg').count() == 1
        screen.locator('#message').fill('Add two mounting holes')
        screen.locator('#sendMessage').click()
        screen.get_by_text('Building and inspecting the model', exact=False).wait_for()
        assert calls[-1]['revision_id'] == 'base'
        projects['fresh']['revisions'].append({**new_rev, 'id': 'changed'})
        runs['fresh'] = {'id': 'run1', 'state': 'ready', 'revision_id': 'changed'}
        screen.get_by_text('Revision ready for review.').wait_for()
        assert screen.locator('#revision').input_value() == 'changed'
        assert screen.locator('#prepareSlice').is_visible()
        screen.locator('#prepareSlice').click()
        assert screen.locator('#sliceSetup').is_visible()
        screen.locator('#viewAngle').select_option('top')
        assert screen.locator('#sliceSetup').is_visible()
        screen.locator('#profile').select_option('sample')
        slice_status = 'queued'
        screen.locator('#sliceRevision').click()
        screen.locator('#reviewCard').wait_for(state='visible')
        assert slice_calls[-1] == ('fresh', 'changed', {'profile_id': 'sample'})
        workspace = screen.locator('.preview-footer')
        review_status = screen.locator('#reviewContent .status')
        download = screen.get_by_role('link', name='Download G-code')
        for slice_status, message in [('queued', 'Slice queued.'), ('processing', 'Slice processing.'),
                                      ('ready', 'G-code ready.')]:
            expect(review_status).to_have_text(slice_status)
            expect(workspace.get_by_text(message, exact=True)).to_be_visible()
            if slice_status != 'ready':
                expect(download).to_be_hidden()
                expect(screen.get_by_role('button', name='Save to Printbuddy')).to_be_hidden()
        expect(workspace).not_to_contain_text('Slice queued.')
        expect(download).to_have_attribute('href', '/api/jobs/new-job/gcode')
        save = screen.get_by_role('button', name='Save to Printbuddy')
        save.click()
        expect(screen.get_by_role('alert')).to_have_text('Library unavailable')
        save.click()
        expect(screen.get_by_role('link', name='Open in Printbuddy')).to_have_attribute(
            'href', 'https://library.example/gcode-viewer?library_file=42')
        expect(save).to_be_hidden()
        screen.locator('#viewAngle').select_option('front')
        assert screen.locator('#reviewCard').is_visible()
        assert screen.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
        if width < 600:
            for button in screen.locator('button:visible').all():
                assert button.bounding_box()['width'] <= width
        screen.get_by_role('button', name='Back to design', exact=True).click()
        expect(workspace).not_to_contain_text('G-code ready.')
        assert not errors, errors
        screen.close()
    projects['unfinished'] = {'id': 'unfinished', 'messages': [], 'revisions': []}
    problem = browser.new_page(**playwright.devices['iPhone 13'])
    problem.route('**/api/**', respond)
    runs['unfinished'] = {'id': 'pending', 'state': 'queued'}
    problem.goto(f'http://127.0.0.1:{server.server_port}/index.html?design=unfinished')
    status = problem.locator('#previewStatus')
    expect(status).to_have_text('Waiting to start…')
    runs['unfinished'].update(state='needs_input', message='How wide is the opening?')
    expect(status).to_contain_text('Waiting for your answer')
    expect(problem.locator('#assistantNotice')).to_have_text('How wide is the opening?')
    problem.locator('#message').fill('Make the opening 8 mm wide')
    problem.locator('#sendMessage').click()
    expect(status).to_contain_text('Building')
    runs['unfinished'].update(state='failed', message='Cannot measure the opening.',
                              message_input='Make the opening 8 mm wide')
    for reload_page in (False, True):
        if reload_page:
            problem.reload()
        expect(status).to_have_text('Preview failed. Cannot measure the opening.')
        expect(status).to_be_visible()
        expect(problem.locator('#message')).to_have_value('Make the opening 8 mm wide')
        expect(problem.locator('#geometry svg')).to_have_count(0)
    problem.close()
    # A session can expire before project creation or before the assistant run starts.
    for with_revision in (False, True):
        runs.clear()
        recovery = browser.new_page(**playwright.devices['iPhone 13'])
        recovery.route('**/api/**', respond)
        url = f'http://127.0.0.1:{server.server_port}/index.html'
        if with_revision:
            url += '?design=plate&rev=one'
        recovery.goto(url)
        expect(recovery.locator('#assistantState')).to_contain_text('Ready')
        if with_revision:
            expect(recovery.locator('#revision')).to_have_value('one')
        draft = 'Widen the foot' if with_revision else 'Make a support foot'
        editor = recovery.locator('#message')
        editor.fill(draft)
        endpoint = '**/api/projects/plate/runs' if with_revision else '**/api/projects'
        def reject_submission(route):
            if route.request.method == 'POST':
                route.fulfill(status=401, json={'error': 'Sign in to Enmesh Studio'})
            else:
                route.fallback()
        recovery.route(endpoint, reject_submission)
        starting_calls = len(calls)
        recovery.locator('#sendMessage').click()
        login = recovery.get_by_role('link', name='Sign in again')
        expect(login).to_be_focused()
        expect(login).to_be_visible()
        expect(login).to_have_attribute('href', '/auth/login')
        expect(login).to_have_attribute('target', '_blank')
        expect(editor).to_have_value(draft)
        assert recovery.url == url
        assert len(calls) == starting_calls
        recovery.unroute(endpoint, reject_submission)
        recovery.locator('#sendMessage').click()
        expect(recovery.locator('#previewStatus')).to_contain_text('Building')
        assert len(calls) == starting_calls + 1
        assert calls[-1]['message'] == draft
        assert calls[-1]['revision_id'] == ('one' if with_revision else None)
        expect(login).to_be_hidden()
        recovery.close()
    runs.clear()
    narrow = browser.new_page(viewport={'width': 320, 'height': 700}, is_mobile=True)
    narrow.route('**/api/**', respond)
    narrow.goto('http://127.0.0.1:' + str(server.server_port) + '/index.html')
    narrow.locator('#designHistory summary').click()
    narrow.locator('#projects button[data-project="plate"]').click()
    narrow.locator('#prepareSlice').click()
    narrow.locator('#profile').select_option('long')
    assert narrow.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
    assert narrow.locator('#viewAngle').evaluate('(el) => parseFloat(getComputedStyle(el).paddingRight) >= 32')
    assert narrow.locator('#profile').evaluate('(el) => parseFloat(getComputedStyle(el).paddingRight) >= 32')
    narrow.get_by_role('button', name='Settings', exact=True).click()
    narrow.get_by_role('button', name='Add profile').click()
    assert narrow.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
    assert narrow.locator('#workspaceSettings').evaluate('(el) => el.scrollWidth <= el.clientWidth')
    narrow.get_by_role('button', name='Close settings').click()
    narrow.close()
    manual = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True)
    manual.route('**/api/**', respond)
    manual.add_init_script('window.open = () => null')
    manual.goto(f'http://127.0.0.1:{server.server_port}/index.html?design=cup&rev=two')
    manual.get_by_role('button', name='Open in FreeCAD').click()
    expect(manual.get_by_role('link', name='Continue to FreeCAD')).to_have_attribute(
        'href', 'https://desktop.example')
    projects['cup']['revisions'].append({**new_rev, 'id': 'edited', 'origin': 'desktop', 'parent_id': 'two'})
    desktop_status.update(state='saved', revision_id='edited')
    expect(manual.locator('#revision')).to_have_value('edited', timeout=10000)
    expect(manual.locator('#sourceName')).to_contain_text('FreeCAD edit')
    manual.locator('#revision').select_option('two')
    manual.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(manual.locator('#sourceName')).to_have_text('Revision 1')
    manual.close()

    session_role[0] = 'viewer'
    viewer = browser.new_page(viewport={'width': 1024, 'height': 768})
    viewer.route('**/api/**', respond)
    viewer.goto('http://127.0.0.1:' + str(server.server_port) + '/index.html')
    viewer.locator('#designHistory summary').click()
    viewer.locator('#projects button[data-project="plate"]').click()
    viewer.locator('#geometry svg').wait_for()
    assert viewer.locator('#newProject').is_hidden()
    assert viewer.locator('#prepareSlice').is_hidden()
    assert viewer.locator('#sliceRevision').is_hidden()
    viewer.close()
    browser.close()
server.shutdown()
print('Workspace describe, revise, slice and source switching passed')
