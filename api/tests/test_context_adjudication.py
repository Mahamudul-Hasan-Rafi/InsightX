from eval.context_adjudication import (aggregate_names_evidence, date_list_evidence, normalized,
    projection_evidence, explicit_no_hold_evidence, decoded_code_evidence)


def result(columns,rows):
    return {'columns':columns,'rows':rows}


def test_projection_preserves_employee_value_association():
    ref=result(['employee','value'],[['A',1],['B',2]])
    assert not projection_evidence(ref,result(['employee','value'],[['A',2],['B',1]]),['employee','value'])['matches']
    assert projection_evidence(ref,result(['value','employee'],[[2,'B'],[1,'A']]),['employee','value'])['matches']


def test_missing_requested_measure_is_not_a_pass():
    ref=result(['late','absent'],[[3,5]])
    assert not projection_evidence(ref,result(['late'],[[3]]),['late','absent'])['matches']


def test_clock_format_exception_is_explicit():
    ref=result(['cutoff'],[['0911']]);gen=result(['cutoff'],[['09:11']])
    assert projection_evidence(ref,gen,['cutoff'],cutoff=True)['matches']
    assert not projection_evidence(ref,result(['cutoff'],[['0941']]),['cutoff'],cutoff=True)['matches']
    assert not projection_evidence(ref,gen,['cutoff'])['matches']
    assert normalized(result(['cutoff'],[[911.5]]),cutoff=True)['rows']==[[911.5]]


def test_date_list_checks_all_dates_and_total():
    ref=result(['absent_date','total_absent_days'],[['2024-05-29T00:00:00',1]])
    assert date_list_evidence(ref,result(['absent_dates','absent_days'],[['2024-05-29',1]]))['matches']
    assert date_list_evidence(ref,result(['absent_date'],[['2024-05-29T00:00:00']]))['matches']
    assert not date_list_evidence(ref,result(['absent_dates','absent_days'],[['2024-05-29',2]]))['matches']
    assert not date_list_evidence(ref,result(['absent_dates'],[['2024-05-30']]))['matches']


def test_explicit_negative_is_not_empty_projection_equivalence():
    ref=result(['employee_name'],[])
    gen=result(['employee_code','employee_name','salary_on_hold','hold_start_date','hold_end_date'],[['000030','Name','No',None,None]])
    assert not projection_evidence(ref,gen,[])['matches']
    identity=result(['employee_code','employee_name'],[['000030','Name']])
    sql='LEFT JOIN PYSALHLD ON PYEFFDTE <= SYSDATE AND PYEXPDTE IS NULL'
    assert explicit_no_hold_evidence(ref,gen,identity,sql)
    renamed=result(['employee_code','employee_name','currently_on_hold','hold_start_date','hold_end_date'],gen['rows'])
    assert explicit_no_hold_evidence(ref,renamed,identity,sql)
    assert not explicit_no_hold_evidence(ref,gen,result(['employee_code','employee_name'],[['000031','Name']]),sql)


def test_bare_code_judgement_requires_the_verified_label_and_namespace():
    ref=result(['permitted_leave_code'],[['LV001']])
    labels=result(['code','label'],[['LV001','Annual']])
    sql="PYHDRCDE = 'LV' AND PYHDRCDE || PYSOFCDE = code"
    assert decoded_code_evidence(ref,result(['leave_type','leave_code'],[['Annual','001']]),labels,sql)
    assert decoded_code_evidence(ref,result(['eligible_leave_type','leave_code'],[['Annual','001']]),labels,sql)
    assert not decoded_code_evidence(ref,result(['leave_type','leave_code'],[['Wrong','001']]),labels,sql)
    assert not decoded_code_evidence(ref,result(['leave_type','leave_code'],[['Annual','001']]),labels,'SELECT code')


def test_aggregate_count_alone_does_not_answer_who():
    ref=result(['employee_name'],[['Alice'],['Bob']])
    assert aggregate_names_evidence(ref,result(['promoted_employee_count','promoted_employees'],[[2,'Alice, Bob']]))
    assert not aggregate_names_evidence(ref,result(['promoted_employee_count'],[[2]]))
    assert not aggregate_names_evidence(ref,result(['promoted_employee_count','promoted_employees'],[[2,'Alice, Chris']]))
