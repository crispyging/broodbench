from report_aggregation import report_buckets


def test_heatmap_uses_joint_observations_not_marginal_inference():
    rows=[dict(family='recall',variant=1,context_size=2048,status='pass'),dict(family='recall',variant=2,context_size=8192,status='fail'),dict(family='json',variant=1,context_size=2048,status='error')]
    report=report_buckets(rows)
    cells={(x['family'],x['context_size']):x for x in report['by_family_context']}
    assert ('json',8192) not in cells
    assert cells['json',2048]['errors']==1
    assert cells['recall',2048]['accuracy']==1
    assert cells['recall',8192]['accuracy']==0
    assert report['unique_families']==2
    assert report['family_macro_accuracy']==.25
