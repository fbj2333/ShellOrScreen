#define _GNU_SOURCE
#include <X11/Xlib.h>
#include <X11/Xatom.h>
#include <pthread.h>
#include <sys/inotify.h>
#include <time.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>

/* Runs inside OSWorld, independently of the Python interpreter lock. */
static pthread_t thread;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int stopping, running, count;
static char video[4096], failure[256], *records;
static size_t length, capacity;
static double first, last, max_gap, max_read;
static Display *display;
enum { DESKTOP, FOCUS, STACK, EXTENTS, STATE, WD, TYPE, TITLE, CLASS, OPACITY,
       HIDDEN, TDESKTOP, DOCK, NOTICE, ATOMS };
static Atom atoms[ATOMS];
static const char *names[ATOMS] = {
 "_NET_CURRENT_DESKTOP", "_NET_ACTIVE_WINDOW", "_NET_CLIENT_LIST_STACKING",
 "_NET_FRAME_EXTENTS", "_NET_WM_STATE", "_NET_WM_DESKTOP", "_NET_WM_WINDOW_TYPE",
 "_NET_WM_NAME", "WM_CLASS", "_NET_WM_WINDOW_OPACITY", "_NET_WM_STATE_HIDDEN",
 "_NET_WM_WINDOW_TYPE_DESKTOP", "_NET_WM_WINDOW_TYPE_DOCK", "_NET_WM_WINDOW_TYPE_NOTIFICATION"
};
static double now(clockid_t clock) {
 struct timespec t; clock_gettime(clock, &t); return t.tv_sec + t.tv_nsec / 1e9;
}
static int window_error(Display *d, XErrorEvent *e) { return 0; }
static unsigned char *property(Window w, Atom atom, unsigned long *n, int *format) {
 Atom type; unsigned long remaining; unsigned char *data = NULL;
 *n = 0; *format = 0;
 if (XGetWindowProperty(display,w,atom,0,65536,False,AnyPropertyType,
                        &type,format,n,&remaining,&data) != Success) *n = 0;
 return data;
}
static unsigned long number(Window w, int atom, unsigned long missing) {
 unsigned long n; int fmt; unsigned char *p=property(w,atoms[atom],&n,&fmt);
 unsigned long v=n && fmt==32 ? ((unsigned long*)p)[0] : missing;
 if(p)XFree(p); return v;
}
static int contains(Window w,int atom,Atom value) {
 unsigned long n; int fmt, found=0; unsigned char *p=property(w,atoms[atom],&n,&fmt);
 if(fmt==32)for(unsigned long i=0;i<n;i++)if(((unsigned long*)p)[i]==value)found=1;
 if(p)XFree(p); return found;
}
static void quoted(FILE *f,const unsigned char *p,size_t n) {
 fputc('"',f);
 for(size_t i=0;i<n && p[i];i++) {
  unsigned char c=p[i];
  if(c=='"'||c=='\\') { fputc('\\',f);fputc(c,f); }
  else if(c<32)fprintf(f,"\\u%04x",c);
  else fputc(c,f);
 }
 fputc('"',f);
}
static void append(char *line,size_t bytes,double stamp,double seconds) {
 pthread_mutex_lock(&lock);
 if(length+bytes+1>capacity) {
  size_t next=(length+bytes+1)*2;char *p=realloc(records,next);
  if(!p) { snprintf(failure,sizeof failure,"sample buffer: %s",strerror(errno));stopping=1; }
  else {records=p;capacity=next;}
 }
 if(!stopping) {
  memcpy(records+length,line,bytes);length+=bytes;records[length]=0;
  if(!count)first=stamp;
  if(count && stamp-last>max_gap)max_gap=stamp-last;
  if(seconds>max_read)max_read=seconds;
  last=stamp;count++;
 }
 pthread_mutex_unlock(&lock);
}
static void *observe(void *unused) {
 display=XOpenDisplay(NULL);
 if(!display) { pthread_mutex_lock(&lock);strcpy(failure,"XOpenDisplay failed");running=0;pthread_mutex_unlock(&lock);return NULL; }
 XSetErrorHandler(window_error);
 for(int i=0;i<ATOMS;i++)atoms[i]=XInternAtom(display,names[i],False);
 Window root=DefaultRootWindow(display);
 int fd=inotify_init1(IN_NONBLOCK|IN_CLOEXEC),watch=-1,active=0;
 double deadline=now(CLOCK_MONOTONIC);
 for(;;) {
  pthread_mutex_lock(&lock);int stop=stopping;char path[4096];strcpy(path,video);pthread_mutex_unlock(&lock);
  if(stop)break;
  if(path[0] && watch<0) {
   watch=inotify_add_watch(fd,path,IN_CLOSE_WRITE);
   if(watch<0) {pthread_mutex_lock(&lock);snprintf(failure,sizeof failure,"watch recording: %s",strerror(errno));pthread_mutex_unlock(&lock);break;}
   active=1;
  }
  char event[65536];if(read(fd,event,sizeof event)>0)active=0;
  double start=now(CLOCK_MONOTONIC);
  unsigned long desk=number(root,DESKTOP,0),focus=number(root,FOCUS,0),n;
  int fmt;unsigned char *stack=property(root,atoms[STACK],&n,&fmt);
  Window geometry_root;int gx,gy;unsigned int width,height,border,depth;
  XGetGeometry(display,root,&geometry_root,&gx,&gy,&width,&height,&border,&depth);
  char *line=NULL;size_t bytes=0;FILE *f=open_memstream(&line,&bytes);
  fprintf(f,"{\"monotonic\":%.9f,\"wall_time\":%.9f,\"recording\":%s,\"screen\":[%d,%d],\"windows\":[",
    start,now(CLOCK_REALTIME),active?"true":"false",width,height);
  int written=0;
  if(fmt==32)for(unsigned long i=n;i>0;i--) {
   Window w=((unsigned long*)stack)[i-1],child;XWindowAttributes attrs;
   if(!XGetWindowAttributes(display,w,&attrs))continue;
   int x,y;if(!XTranslateCoordinates(display,w,root,0,0,&x,&y,&child))continue;
   unsigned long ne;int fe;unsigned char *ext=property(w,atoms[EXTENTS],&ne,&fe);
   unsigned long edges[4]={0,0,0,0};if(fe==32 && ne>=4)memcpy(edges,ext,sizeof edges);if(ext)XFree(ext);
   unsigned long wd=number(w,WD,desk);
   int mapped=attrs.map_state==IsViewable && !contains(w,STATE,atoms[HIDDEN]) && (wd==desk||wd==0xffffffffUL);
   int utility=contains(w,TYPE,atoms[TDESKTOP])||contains(w,TYPE,atoms[DOCK])||contains(w,TYPE,atoms[NOTICE]);
   unsigned long nt,nc;int ft,fc;unsigned char *title=property(w,atoms[TITLE],&nt,&ft);
   if(!nt) {if(title)XFree(title);title=property(w,XA_WM_NAME,&nt,&ft);}
   unsigned char *klass=property(w,atoms[CLASS],&nc,&fc);size_t offset=0;
   if(klass) {size_t size=strnlen((char*)klass,nc);if(size+1<nc)offset=size+1;}
   if(written++)fputc(',',f);
   fprintf(f,"{\"id\":%lu,\"title\":",w);quoted(f,title,nt);
   fputs(",\"app\":",f);quoted(f,klass?klass+offset:NULL,nc-offset);
   fprintf(f,",\"position\":[%ld,%ld,%lu,%lu],\"foreground\":%s,\"mapped\":%s,\"utility\":%s,\"opaque\":%s}",
     x-(long)edges[0],y-(long)edges[2],attrs.width+edges[0]+edges[1],attrs.height+edges[2]+edges[3],
     focus==w?"true":"false",mapped?"true":"false",utility?"true":"false",number(w,OPACITY,0xffffffffUL)>=0xffffff00UL?"true":"false");
   if(title)XFree(title);if(klass)XFree(klass);
  }
  if(stack)XFree(stack);
  fprintf(f,"],\"read_seconds\":%.6f}\n",now(CLOCK_MONOTONIC)-start);fclose(f);
  append(line,bytes,start,now(CLOCK_MONOTONIC)-start);free(line);
  deadline+=.5;double current=now(CLOCK_MONOTONIC);
  if(deadline<current)deadline=current;
  struct timespec wake={(time_t)deadline,(long)((deadline-(time_t)deadline)*1e9)};
  while(clock_nanosleep(CLOCK_MONOTONIC,TIMER_ABSTIME,&wake,NULL)==EINTR){}
 }
 if(fd>=0)close(fd);XCloseDisplay(display);
 pthread_mutex_lock(&lock);running=0;pthread_mutex_unlock(&lock);return NULL;
}
int sampler_start(void) {
 XInitThreads();pthread_mutex_lock(&lock);
 if(running){pthread_mutex_unlock(&lock);return -1;}
 free(records);records=NULL;length=capacity=0;count=0;stopping=0;running=1;
 video[0]=failure[0]=0;first=last=max_gap=max_read=0;pthread_mutex_unlock(&lock);
 return pthread_create(&thread,NULL,observe,NULL);
}
void sampler_video(const char *path) {pthread_mutex_lock(&lock);snprintf(video,sizeof video,"%s",path);pthread_mutex_unlock(&lock);}
void sampler_stop(void) {pthread_mutex_lock(&lock);stopping=1;pthread_mutex_unlock(&lock);pthread_join(thread,NULL);}
const char *sampler_records(void) {return records?records:"";}
const char *sampler_status(void) {
 static _Thread_local char buffer[1024];pthread_mutex_lock(&lock);
 snprintf(buffer,sizeof buffer,"{\"running\":%s,\"samples\":%d,\"first_monotonic\":%.9f,\"last_monotonic\":%.9f,\"now_monotonic\":%.9f,\"max_sample_gap_seconds\":%.6f,\"max_read_seconds\":%.6f,\"error\":\"%s\"}",
 running?"true":"false",count,first,last,now(CLOCK_MONOTONIC),max_gap,max_read,failure);
 pthread_mutex_unlock(&lock);return buffer;
}
