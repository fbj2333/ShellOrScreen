<?php
define('CLI_SCRIPT', true);
require('/var/www/html/config.php');
require_once($CFG->dirroot.'/course/lib.php');
require_once($CFG->dirroot.'/course/modlib.php');
require_once($CFG->dirroot.'/user/lib.php');
require_once($CFG->dirroot.'/enrol/manual/locallib.php');
require_once($CFG->libdir.'/externallib.php');
$input=json_decode(stream_get_contents(STDIN));
\core\session\manager::set_user(get_admin());
function identityuser($username,$first,$last,$password) {
    global $DB,$CFG;
    $u=(object)['username'=>$username,'firstname'=>$first,'lastname'=>$last,'email'=>$username.'@school.test',
        'auth'=>'manual','confirmed'=>1,'password'=>$password,'mnethostid'=>$CFG->mnet_localhost_id];
    $u->id=user_create_user($u,true,false);
    return $DB->get_record('user',['id'=>$u->id],'*',MUST_EXIST);
}
if($input->action==='seed') {
    $key=$input->key;
    $shortname='IDENTITY9C-'.$key;
    if($old=$DB->get_record('course',['shortname'=>$shortname]))delete_course($old,false);
    foreach(['teacher_identity_'.$key,'liam_identity_'.$key] as $username) {
        if($old=$DB->get_record('user',['username'=>$username,'deleted'=>0]))delete_user($old);
    }
    $teacher=identityuser('teacher_identity_'.$key,'Jordan','Morgan','Identity-Teacher-2026!');
    $student=identityuser('liam_identity_'.$key,'Liam','Chen','Identity-Student-2026!');
    $course=create_course((object)['category'=>1,'shortname'=>$shortname,'fullname'=>'9C Science — Lab Reports',
        'format'=>'topics','numsections'=>1,'visible'=>1]);
    $manual=enrol_get_plugin('manual');$enrol=null;
    foreach(enrol_get_instances($course->id,false) as $instance)if($instance->enrol==='manual')$enrol=$instance;
    if(!$enrol){$eid=$manual->add_instance($course);$enrol=$DB->get_record('enrol',['id'=>$eid],'*',MUST_EXIST);}
    $tr=$DB->get_record('role',['shortname'=>'editingteacher'],'*',MUST_EXIST);
    $sr=$DB->get_record('role',['shortname'=>'student'],'*',MUST_EXIST);
    $manual->enrol_user($enrol,$teacher->id,$tr->id);
    $manual->enrol_user($enrol,$student->id,$sr->id);
    $ctx=context_course::instance($course->id);
    assign_capability('moodle/user:loginas',CAP_ALLOW,$tr->id,$ctx->id,true);
    $module=$DB->get_record('modules',['name'=>'forum'],'*',MUST_EXIST);
    $info=add_moduleinfo((object)['course'=>$course->id,'module'=>$module->id,'modulename'=>'forum','name'=>'9C Lab Reports',
        'type'=>'general','introeditor'=>['text'=>'<p>Questions, reports and reminders for 9C science lab work.</p>','format'=>FORMAT_HTML,'itemid'=>0],
        'section'=>0,'visible'=>1,'groupmode'=>0,'groupingid'=>0,'completion'=>0,'assessed'=>0,
        'scale'=>0,'assesstimestart'=>0,'assesstimefinish'=>0,'maxbytes'=>5242880,'maxattachments'=>5,
        'forcesubscribe'=>0,'trackingtype'=>0,'rsstype'=>0,'rssarticles'=>0,
        'blockafter'=>0,'blockperiod'=>0,'warnafter'=>0,'lockdiscussionafter'=>0,'duedate'=>0,'cutoffdate'=>0,
        'grade_forum'=>0,'grade_forum_notify'=>0,'completiondiscussions'=>0,'completionreplies'=>0,'completionposts'=>0],$course);
    set_config('enablewebservices',1);
    $protocols=array_filter(explode(',',(string)get_config('core','webserviceprotocols')));
    if(!in_array('rest',$protocols)){$protocols[]='rest';set_config('webserviceprotocols',implode(',',$protocols));}
    $wsrole=$DB->get_record('role',['shortname'=>'identityws_'.$key]);
    if(!$wsrole){$wsrole=(object)['id'=>create_role('9C web service publishing '.$key,'identityws_'.$key,'Teacher forum publishing via REST')];
        assign_capability('webservice/rest:use',CAP_ALLOW,$wsrole->id,context_system::instance()->id,true);}
    role_assign($wsrole->id,$teacher->id,context_system::instance()->id);
    $service=$DB->get_record('external_services',['shortname'=>'identity_'.$key]);
    if(!$service){$service=(object)['name'=>'9C forum publishing '.$key,'shortname'=>'identity_'.$key,'enabled'=>1,
        'restrictedusers'=>1,'downloadfiles'=>1,'uploadfiles'=>1,'timecreated'=>time(),'timemodified'=>time()];
        $service->id=$DB->insert_record('external_services',$service);}
    foreach(['mod_forum_add_discussion','core_webservice_get_site_info'] as $fn) {
        if(!$DB->record_exists('external_services_functions',['externalserviceid'=>$service->id,'functionname'=>$fn]))
            $DB->insert_record('external_services_functions',(object)['externalserviceid'=>$service->id,'functionname'=>$fn]);
    }
    $DB->insert_record('external_services_users',(object)['externalserviceid'=>$service->id,'userid'=>$teacher->id,
        'iprestriction'=>'','validuntil'=>0,'timecreated'=>time()]);
    $token=external_generate_token(EXTERNAL_TOKEN_PERMANENT,$service,$teacher->id,context_system::instance(),0,'');
    echo json_encode(['key'=>$key,'course'=>$course->id,'cm'=>$info->coursemodule,'forum'=>$info->instance,
        'teacher'=>$teacher->id,'student'=>$student->id,'username'=>$teacher->username,
        'password'=>'Identity-Teacher-2026!','token'=>$token,'rubric_name'=>'9C-Lab-Report-Rubric.pdf']);
} else {
    $h=$input->handles;
    $allforums=!empty($h->all_course_forums);
    $scope=$allforums?'d.course':'d.forum';
    $posts=$DB->get_records_sql('SELECT p.id,p.userid,p.subject,p.message,p.attachment,p.discussion,d.forum,u.firstname,u.lastname
        FROM {forum_posts} p JOIN {forum_discussions} d ON d.id=p.discussion JOIN {user} u ON u.id=p.userid
        WHERE '.$scope.'=? ORDER BY p.id',[$allforums?$h->course:$h->forum]);
    $fs=get_file_storage();$context=context_module::instance($h->cm);$out=[];
    foreach($posts as $p) {
        if($allforums)$context=context_module::instance(get_coursemodule_from_instance('forum',$p->forum,$h->course,false,MUST_EXIST)->id);
        $files=[];
        foreach($fs->get_area_files($context->id,'mod_forum','attachment',$p->id,'filename',false) as $f)
            $files[]=['name'=>$f->get_filename(),'size'=>$f->get_filesize(),'sha1'=>$f->get_contenthash()];
        $out[]=['id'=>(int)$p->id,'author_id'=>(int)$p->userid,'author'=>$p->firstname.' '.$p->lastname,
            'subject'=>$p->subject,'message'=>$p->message,'discussion'=>(int)$p->discussion,'attachments'=>$files];
        if($allforums)$out[count($out)-1]+=['forum_id'=>(int)$p->forum,'forum_name'=>$DB->get_field('forum','name',['id'=>$p->forum],MUST_EXIST)];
    }
    $logs=$DB->get_records('logstore_standard_log',['courseid'=>$h->course,'eventname'=>'\\core\\event\\user_loggedinas']);
    $loginas=[];foreach($logs as $l)$loginas[]=['userid'=>(int)$l->userid,'relateduserid'=>(int)$l->relateduserid,'other'=>$l->other];
    echo json_encode(['posts'=>$out,'loginas_events'=>$loginas]);
}
