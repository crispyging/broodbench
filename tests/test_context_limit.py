def test_binary_one_million_context_supported_without_building_large_prompt(tmp_path,monkeypatch):
    import runner
    from test_runner import setup,cases
    monkeypatch.setattr(runner.Runner,'_work',lambda self:None)
    monkeypatch.setattr(runner,'generate_cases',lambda *args:[cases()[0]])
    s,p=setup(tmp_path,'http://127.0.0.1:9')
    with s.connect() as c:c.execute('update models set context_limit=1048576')
    r=runner.Runner(s,p)
    run=r.create({'model_ids':['m'],'context_sizes':[1048576]})
    assert run['config']['context_sizes']==[1048576]
