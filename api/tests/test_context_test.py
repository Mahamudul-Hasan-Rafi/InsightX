"""Guard answer association and required-field grading in test remeasurement."""
from eval.context_test import comparisons


def test_rejects_swapped_employee_measures_even_if_column_bags_match():
    case={'question':'List each employee and their hours','golden_sql':'SELECT employee_name, hours FROM t'}
    ref={'columns':['employee_name','hours'],'rows':[['Alice',2],['Bob',8]]}
    gen={'columns':['name','hours'],'rows':[['Alice',8],['Bob',2]]}
    result=comparisons(case,ref,gen)
    assert result['historical_automatic']=='EQUIVALENT'
    assert not result['correct']


def test_allows_renamed_columns_and_unasked_helper_id():
    case={'question':'List each employee and their hours','golden_sql':'SELECT employee_id, employee_name, hours FROM t'}
    ref={'columns':['employee_id','employee_name','hours'],'rows':[[1,'Alice',2],[2,'Bob',8]]}
    gen={'columns':['person','time'],'rows':[['Bob',8],['Alice',2]]}
    assert comparisons(case,ref,gen)['correct']


def test_count_alone_does_not_answer_who():
    case={'question':'Who worked overtime?','golden_sql':'SELECT employee_name FROM t'}
    ref={'columns':['employee_name'],'rows':[['Alice'],['Bob']]}
    gen={'columns':['total'],'rows':[[2]]}
    assert not comparisons(case,ref,gen)['correct']


def test_ranking_order_is_still_required():
    case={'question':'Rank employees by highest hours','golden_sql':'SELECT employee_name, hours FROM t ORDER BY hours DESC'}
    ref={'columns':['employee_name','hours'],'rows':[['Bob',8],['Alice',2]]}
    gen={'columns':['employee_name','hours'],'rows':[['Alice',2],['Bob',8]]}
    assert not comparisons(case,ref,gen)['correct']


def test_count_alias_containing_no_does_not_drop_the_only_measure():
    case={'question':'How many employees had no absences?','golden_sql':'SELECT COUNT(*) AS staff_with_no_absence FROM t'}
    ref={'columns':['staff_with_no_absence'],'rows':[[12]]}
    gen={'columns':['employees_without_absence'],'rows':[[12]]}
    assert comparisons(case,ref,gen)['correct']
    gen['rows']=[[13]]
    result=comparisons(case,ref,gen)
    assert result['historical_automatic']=='EQUIVALENT'  # Exposes the old helper-name bug.
    assert not result['correct']
