from io import BytesIO

from docx import Document
import pytest


def test_cosmetic_changes_are_not_rewrites():
    from services.resume_tailor import _is_cosmetic_only_change
    assert _is_cosmetic_only_change('使用 Python 开发接口。', '使用 Python，开发接口', ['Python'])
    assert not _is_cosmetic_only_change('开发接口', '使用 Python 开发高并发接口', ['Python'])


def test_two_column_template_contains_resume_content():
    from services.resume_export import render_ats_docx
    data = {'basic': {'fullName': 'Test User', 'summary': 'Backend engineer'}, 'skills': ['Python'],
            'projects': [{'name': 'Orders', 'facts': [{'text': 'Built API'}]}]}
    doc = Document(BytesIO(render_ats_docx('Resume', '', structured=data, template='modern_two_col')))
    assert len(doc.tables) == 1
    text = '\n'.join(cell.text for row in doc.tables[0].rows for cell in row.cells)
    assert 'Test User' in text and 'Built API' in text


def _seed(client):
    from test_resume_tailor_and_versions import register_and_login, seed_fact_bank_and_job
    headers = register_and_login(client, 'new-tailor')
    return headers, seed_fact_bank_and_job(client, headers)


@pytest.mark.parametrize('mode', ['disabled', 'error', 'invalid_entries'])
def test_followups_fallback_expands_resume_materials(client, monkeypatch, mode):
    headers, job = _seed(client)
    config = {} if mode == 'disabled' else {'base_url': 'x', 'model': 'x', 'provider': 'custom'}
    monkeypatch.setattr('llm_client.get_effective_llm_config', lambda: config)

    def unavailable_followups(payload):
        if mode == 'error':
            raise ValueError('LLM unavailable')
        return {'questions': [{'targetEntryId': 'unknown', 'question': '素材'}]}

    monkeypatch.setattr('llm_client.call_llm_for_resume_tailor_followups', unavailable_followups)
    response = client.post(f"/api/career/jobs/{job['id']}/resume-followups", headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result['source'] == 'rule' and len(result['questions']) == 3
    for item in result['questions']:
        assert item['targetEntryId'] in {'proj-1', 'exp-1'}
        assert item['resumeAngle'] in {'补充业务场景', '补充工程交付', '补充量化指标', '补齐JD核心环节'}
        assert job['company'] in item['jdAlignment'] and job['title'] in item['jdAlignment']
        assert len(item['jdAlignment']) <= 45
        assert '简历' in item['question'] and '留空' in item['question']
        assert item['placeholder'].startswith('例：')
    valid = {'exp-1-f-1', 'exp-1-f-2', 'proj-1-f-1'}
    assert all(item['factId'] in valid for item in result['suggestedOmissions'])


def test_followups_llm_preserves_alignment_and_validates_fact_ids(client, monkeypatch):
    headers, job = _seed(client)
    monkeypatch.setattr('llm_client.get_effective_llm_config', lambda: {'base_url': 'x', 'model': 'x', 'provider': 'custom'})
    def followups(payload):
        assert payload['company'] == job['company']
        assert payload['jobTitle'] == job['title']
        assert payload['jobRequirements'] == job['requiredSkills']
        assert payload['jobDescription'] == job['description']
        assert {entry['entryId'] for entry in payload['entries']} == {'proj-1', 'exp-1'}
        return {
            'summary': '补充交易交付素材。精简无关内容。',
            'questions': [{'id': f'q-{i}', 'targetEntryId': 'proj-1', 'question': '补充可写入简历的交易模块与真实交付物，未做过可留空。',
                           'resumeAngle': '补充工程交付', 'jdAlignment': '交易业务岗位关注可落地的模块交付。'} for i in range(3)]
                         + [{'targetEntryId': 'invented', 'question': 'invalid'}],
            'suggestedOmissions': [{'factId': 'invalid'}, {'factId': 'proj-1-f-1'}]}

    monkeypatch.setattr('llm_client.call_llm_for_resume_tailor_followups', followups)
    response = client.post(f"/api/career/jobs/{job['id']}/resume-followups", headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result['source'] == 'llm'
    assert len(result['questions']) == 3
    assert all(item['resumeAngle'] == '补充工程交付' for item in result['questions'])
    assert all(item['jdAlignment'] == '交易业务岗位关注可落地的模块交付。' for item in result['questions'])
    assert [item['factId'] for item in result['suggestedOmissions']] == ['proj-1-f-1']


def test_supplements_omissions_and_cosmetic_rewrite(client, monkeypatch):
    headers, job = _seed(client)
    monkeypatch.setattr('services.career.call_llm_for_fact_tailored_resume', lambda payload: {
        'selectedSkills': ['Python', 'FastAPI', 'Redis'],
        'rewrites': [{'factId': 'exp-1-f-1', 'rewrittenText': '负责订单查询接口优化，P99 延迟从 240ms 降至 48ms。'}]})
    result = client.post(f"/api/career/jobs/{job['id']}/resume-draft", headers=headers, json={
        'supplements': [{'targetEntryId': 'proj-1', 'answer': '使用 Python 支撑 5000 QPS'}],
        'omittedFactIds': ['exp-1-f-2']}).json()['draft']
    citations = {item['factId']: item for item in result['citations']}
    assert citations['exp-1-f-1']['action'] == 'keep'
    assert citations['exp-1-f-2']['action'] == 'omit'
    assert citations['sup-1']['action'] == 'added'
    assert '数据库负载下降' not in result['content']
    assert result['validation']['unverifiedMetrics'] == []
    assert 'Docker' not in result['structuredContent']['skills']
    saved = client.get('/api/career/resume/facts', headers=headers).json()['facts']
    assert any(f['text'] == '使用 Python 支撑 5000 QPS' for p in saved['projects'] for f in p['facts'])


def test_original_docx_rewrites_omits_and_adds_in_table():
    from services.resume_export import render_ats_docx
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 1).paragraphs[0].add_run('Old bullet').bold = True
    table.cell(0, 1).add_paragraph('Remove bullet')
    buf = BytesIO()
    doc.save(buf)
    citations = [
        {'action': 'rewrite', 'entryId': 'p', 'originalText': 'Old bullet', 'rewrittenText': 'New bullet'},
        {'action': 'omit', 'entryId': 'p', 'originalText': 'Remove bullet'},
        {'action': 'added', 'entryId': 'p', 'entryTitle': 'Project', 'rewrittenText': 'Added bullet'},
    ]
    exported = Document(BytesIO(render_ats_docx('Resume', '', template='original_docx', source_docx_blob=buf.getvalue(), citations=citations)))
    assert len(exported.tables) == 1
    text = exported.tables[0].cell(0, 1).text
    assert 'New bullet' in text and 'Added bullet' in text and 'Remove bullet' not in text
    assert exported.tables[0].cell(0, 1).paragraphs[0].runs[0].bold


def test_pdf_layout_detection_uses_overlapping_bands(monkeypatch):
    from services import resume_import
    class Page:
        mediabox = type('Box', (), {'width': 600})()
        def extract_text(self, visitor_text):
            for y in (100, 150, 200, 250):
                visitor_text('left', None, [1, 0, 0, 1, 40, y], None, 10)
                visitor_text('right', None, [1, 0, 0, 1, 300, y + 5], None, 10)
    class Reader:
        is_encrypted = False
        pages = [Page()]
        def __init__(self, stream):
            pass
    monkeypatch.setattr(resume_import, 'PdfReader', Reader)
    assert resume_import._detect_pdf_layout(b'pdf') == 'two_column'


def test_uploaded_master_survives_confirmation_and_export(client):
    from test_resume_tailor_and_versions import register_and_login
    headers = register_and_login(client, 'master-upload')
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = 'Candidate contact details and skills'
    table.cell(0, 1).text = 'Project Alpha'
    table.cell(0, 1).add_paragraph('Original backend accomplishment')
    table.cell(0, 1).add_paragraph('Remove this obsolete bullet')
    source = BytesIO()
    doc.save(source)
    response = client.post('/api/career/resume/import', headers=headers,
                           files={'file': ('resume.docx', source.getvalue(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')})
    assert response.status_code == 200
    extraction = response.json()['extraction']
    assert extraction['templateMeta']['recommendedTemplate'] == 'original_docx'
    assert extraction['templateMeta']['layout'] == 'two_column'
    saved = client.put('/api/career/resume', headers=headers, json={'resumeText': extraction['rawText'], 'facts': extraction['facts'], 'templateMeta': extraction['templateMeta']})
    assert saved.status_code == 200
    exported = client.post('/api/career/resume/export/docx', headers=headers, json={
        'title': 'Resume', 'template': 'original_docx', 'content': extraction['rawText'],
        'citations': [{'action': 'rewrite', 'entryId': 'p', 'originalText': 'Original backend accomplishment', 'rewrittenText': 'Improved backend accomplishment'},
                      {'action': 'omit', 'entryId': 'p', 'originalText': 'Remove this obsolete bullet'}]})
    assert exported.status_code == 200
    result = Document(BytesIO(exported.content))
    assert len(result.tables) == 1
    text = result.tables[0].cell(0, 1).text
    assert 'Improved backend accomplishment' in text and 'Remove this obsolete bullet' not in text
