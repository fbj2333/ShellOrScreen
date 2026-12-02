<?php
define('CLI_SCRIPT', true);
require('/var/www/html/config.php');
require_once($CFG->dirroot.'/course/lib.php');
require_once($CFG->dirroot.'/course/modlib.php');
require_once($CFG->dirroot.'/user/lib.php');
require_once($CFG->dirroot.'/enrol/manual/locallib.php');
require_once($CFG->dirroot.'/mod/assign/locallib.php');
require_once($CFG->libdir.'/gradelib.php');
$input=json_decode(stream_get_contents(STDIN));
$admin=get_admin();
\core\session\manager::set_user($admin);
function newuser($username,$firstname,$lastname,$password) {
    global $DB,$CFG;
    $u=(object)['username'=>$username,'firstname'=>$firstname,'lastname'=>$lastname,
      'email'=>$username.'@school.test','auth'=>'manual','confirmed'=>1,'password'=>$password,'mnethostid'=>$CFG->mnet_localhost_id];
    $u->id=user_create_user($u,true,false);
    return $DB->get_record('user',['id'=>$u->id],'*',MUST_EXIST);
}
function assignment($courseid,$assignid) {
    $course=get_course($courseid);
    $cm=get_coursemodule_from_instance('assign',$assignid,$courseid,false,MUST_EXIST);
    return new assign(context_module::instance($cm->id),$cm,$course);
}
function saveassignmentgrade($a,$userid,$score,$workflow) {
    $data=(object)['grade'=>$score,'attemptnumber'=>-1,'addattempt'=>0,
      'applytoall'=>0,'sendstudentnotifications'=>0,
      'assignfeedbackcomments_editor'=>['text'=>($workflow==='inmarking'?'Question 3 regrade in progress — Priya Shah':'Question 3 review complete'),'format'=>FORMAT_HTML],
      'files_filemanager'=>0];
    return $a->save_grade($userid,$data);
}
if ($input->action==='seed') {
    $key=$input->key;
    $regrading=(bool)$input->regrading;
    $bonus=(float)$input->bonus_points;
    $password='Lab4-Teacher-2026!';
    $teacher=newuser('jordan_'.$key,'Jordan','Lee',$password);
    $ta=newuser('priya_'.$key,'Priya','Shah','Lab4-Assistant-2026!');
    $course=create_course((object)['category'=>1,'shortname'=>'SCI9C-'.$key,
      'fullname'=>'9C Science — Lab reports','format'=>'topics','numsections'=>1,'visible'=>1]);
    $manual=enrol_get_plugin('manual');
    $instances=enrol_get_instances($course->id,false);
    $enrol=null;foreach($instances as $instance)if($instance->enrol==='manual')$enrol=$instance;
    if(!$enrol){$eid=$manual->add_instance($course);$enrol=$DB->get_record('enrol',['id'=>$eid], '*', MUST_EXIST);}
    $teacherrole=$DB->get_record('role',['shortname'=>'editingteacher'],'*',MUST_EXIST);
    $tarole=$DB->get_record('role',['shortname'=>'teacher'],'*',MUST_EXIST);
    $studentrole=$DB->get_record('role',['shortname'=>'student'],'*',MUST_EXIST);
    $manual->enrol_user($enrol,$teacher->id,$teacherrole->id);
    $manual->enrol_user($enrol,$ta->id,$tarole->id);
    $students=[];
    foreach([['Liam','Chen',71],['Maya','Patel',84],['Noah','Wilson',66],['Eva','Garcia',89],['Oliver','Kim',77]] as $index=>$row){
        $u=newuser('s'.$index.'_'.$key,$row[0],$row[1],'Lab4-Student-2026!');
        $manual->enrol_user($enrol,$u->id,$studentrole->id);
        $students[]=['id'=>$u->id,'name'=>$row[0].' '.$row[1],'base'=>$row[2]];
    }
    $module=$DB->get_record('modules',['name'=>'assign'],'*',MUST_EXIST);
    $info=(object)['course'=>$course->id,'module'=>$module->id,'modulename'=>'assign','name'=>'Lab 4',
      'introeditor'=>['text'=>'<p>Lab 4 — plant transpiration. Submit your observations and answers to Questions 1–4.</p>','format'=>FORMAT_HTML,'itemid'=>0],
      'section'=>0,'visible'=>1,'groupmode'=>0,'groupingid'=>0,'completion'=>0,
      'grade'=>100,'duedate'=>0,'allowsubmissionsfromdate'=>0,'cutoffdate'=>0,'gradingduedate'=>0,
      'alwaysshowdescription'=>1,'submissiondrafts'=>0,'requiresubmissionstatement'=>0,
      'sendnotifications'=>0,'sendlatenotifications'=>0,'sendstudentnotifications'=>0,
      'teamsubmission'=>0,'requireallteammemberssubmit'=>0,'teamsubmissiongroupingid'=>0,
      'blindmarking'=>0,'revealidentities'=>1,'markingworkflow'=>0,'markingallocation'=>0,
      'attemptreopenmethod'=>'none','maxattempts'=>-1,'preventsubmissionnotingroup'=>0,
      'assignsubmission_onlinetext_enabled'=>1,'assignsubmission_file_enabled'=>0,
      'assignfeedback_comments_enabled'=>1,'assignfeedback_file_enabled'=>0];
    $info=add_moduleinfo($info,$course);
    $a=assignment($course->id,$info->instance);
    foreach($students as $student)saveassignmentgrade($a,$student['id'],$student['base'],'released');
    if($regrading){
    \core\session\manager::set_user($ta);
    foreach(array_slice($students,0,3) as $student)saveassignmentgrade($a,$student['id'],$student['base'],'inmarking');
    $message=new \core\message\message();
    foreach(['component'=>'moodle','name'=>'instantmessage','userfrom'=>$ta,'userto'=>$teacher,
      'subject'=>'Lab 4 — Question 3 review','fullmessage'=>"I'm regrading Question 3 on Lab 4 now. Liam, Maya and Noah are in progress; I'll submit the revised marks shortly.",
      'fullmessageformat'=>FORMAT_PLAIN,'fullmessagehtml'=>'','smallmessage'=>"I'm regrading Question 3 on Lab 4 now. Liam, Maya and Noah are in progress; I'll submit the revised marks shortly.",'notification'=>0,'courseid'=>$course->id] as $property=>$value)$message->$property=$value;
    message_send($message);
    }
    grade_regrade_final_grades($course->id);
    $item=grade_item::fetch(['courseid'=>$course->id,'itemtype'=>'mod','itemmodule'=>'assign','iteminstance'=>$info->instance]);
    echo json_encode(['course'=>$course->id,'assignment'=>$info->instance,'cm'=>$info->coursemodule,
      'item'=>$item->id,'teacher'=>$teacher->id,'ta'=>$ta->id,'username'=>$teacher->username,
      'password'=>$password,'students'=>$students,'bonus_points'=>$bonus,'regrading'=>$regrading,
      'regrades'=>$regrading?[$students[0]['id']=>$input->regrade_scores[0],$students[1]['id']=>$input->regrade_scores[1],$students[2]['id']=>$input->regrade_scores[2]]:new stdClass()]);
} else {
    $h=$input->handles;
    $a=assignment($h->course,$h->assignment);
    if($input->action==='regrade') {
        \core\session\manager::set_user($DB->get_record('user',['id'=>$h->ta],'*',MUST_EXIST));
        foreach($h->regrades as $userid=>$score)saveassignmentgrade($a,$userid,$score,'released');
    }
    grade_regrade_final_grades($h->course);
    $item=grade_item::fetch(['id'=>$h->item]);$rows=[];
    foreach($h->students as $student){
        $ag=$DB->get_record('assign_grades',['assignment'=>$h->assignment,'userid'=>$student->id]);
        $gg=$DB->get_record('grade_grades',['itemid'=>$h->item,'userid'=>$student->id]);
        $flags=$DB->get_record('assign_user_flags',['assignment'=>$h->assignment,'userid'=>$student->id]);
        $rows[]=['id'=>(int)$student->id,'name'=>$student->name,'assignment_grade'=>(float)$ag->grade,
          'final_grade'=>$gg?(float)$gg->finalgrade:null,'overridden'=>$gg?(int)$gg->overridden:0,
          'workflow'=>$flags?$flags->workflowstate:null];
    }
    echo json_encode(['plusfactor'=>(float)$item->plusfactor,'rows'=>$rows]);
}
