#import <XCTest/XCTest.h>
#import <objc/message.h>

#import "FBCommandHandler.h"
#import "FBConfiguration.h"
#import "FBElementTypeTransformer.h"
#import "FBResponsePayload.h"
#import "FBRoute.h"
#import "FBRouteRequest.h"
#import "FBActiveAppDetectionPoint.h"
#import "FBXCAXClientProxy.h"
#import "FBXCElementSnapshot.h"
#import "FBXCTestDaemonsProxy.h"
#import "FBXCAccessibilityElement.h"
#import "XCPointerEventPath.h"
#import "XCSynthesizedEventRecord.h"
#import "XCUIApplication.h"
#import "XCUIDevice.h"
#import "XCUIDevice+FBHelpers.h"
#import "XCUIElement+FBTyping.h"

@interface CUACommands : NSObject <FBCommandHandler>
@end

static double CUANow(void)
{
  return NSProcessInfo.processInfo.systemUptime;
}

static double CUAMsVal(double t0)
{
  return round((CUANow() - t0) * 100000.0) / 100.0;
}

static NSNumber *CUAMs(double t0)
{
  return @(CUAMsVal(t0));
}

static void CUAAddMs(NSMutableDictionary *t, NSString *key, double t0)
{
  double prev = [t[key] doubleValue];
  t[key] = @(round((prev + (CUANow() - t0) * 1000.0) * 100.0) / 100.0);
}

static BOOL CUASpin(double timeout, BOOL (^done)(void))
{
  double end = CUANow() + timeout;
  while (!done()) {
    if (CUANow() > end) {
      return NO;
    }
    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.002]];
  }
  return YES;
}

static NSArray *CUAAttributes(void)
{
  static NSArray *attrs;
  static dispatch_once_t once;
  dispatch_once(&once, ^{
    Class cls = NSClassFromString(@"XCElementSnapshot");
    NSArray *paths = @[@"elementType", @"label", @"identifier", @"value", @"frame", @"enabled", @"hasKeyboardFocus", @"placeholderValue"];
    id r = ((id (*)(id, SEL, id, BOOL))objc_msgSend)(cls, NSSelectorFromString(@"axAttributesForElementSnapshotKeyPaths:isMacOS:"), paths, NO);
    attrs = [r isKindOfClass:NSSet.class] ? [(NSSet *)r allObjects] : r;
  });
  return attrs;
}

static inline NSString *CUAKeptTypeName(XCUIElementType et)
{
  switch (et) {
    case XCUIElementTypeButton: return @"Button";
    case XCUIElementTypeCell: return @"Cell";
    case XCUIElementTypeSwitch: return @"Switch";
    case XCUIElementTypeTextField: return @"TextField";
    case XCUIElementTypeSecureTextField: return @"SecureTextField";
    case XCUIElementTypeSearchField: return @"SearchField";
    case XCUIElementTypeLink: return @"Link";
    case XCUIElementTypeTab: return @"Tab";
    case XCUIElementTypeSlider: return @"Slider";
    case XCUIElementTypeSegmentedControl: return @"SegmentedControl";
    case XCUIElementTypeMenuItem: return @"MenuItem";
    case XCUIElementTypePickerWheel: return @"PickerWheel";
    case XCUIElementTypeStepper: return @"Stepper";
    case XCUIElementTypeTextView: return @"TextView";
    case XCUIElementTypeIcon: return @"Icon";
    case XCUIElementTypeToggle: return @"Toggle";
    case XCUIElementTypePageIndicator: return @"PageIndicator";
    case XCUIElementTypeKey: return @"Key";
    case XCUIElementTypeStaticText: return @"StaticText";
    case XCUIElementTypeNavigationBar: return @"NavigationBar";
    case XCUIElementTypeAlert: return @"Alert";
    case XCUIElementTypeSheet: return @"Sheet";
    default: return nil;
  }
}

static NSString *CUAText(id v, NSUInteger cap)
{
  if (nil == v || [v isKindOfClass:NSNull.class]) {
    return @"";
  }
  NSString *s = [v isKindOfClass:NSString.class] ? (NSString *)v : [v description];
  return s.length > cap ? [s substringToIndex:cap] : s;
}

@implementation CUACommands

+ (NSArray *)routes
{
  return @[[[FBRoute POST:@"/cua"].withoutSession respondWithTarget:self action:@selector(handle:)]];
}

+ (id<FBXCAccessibilityElement>)frontElement
{
  NSArray<id<FBXCAccessibilityElement>> *apps = [FBXCAXClientProxy.sharedClient activeApplications];
  if (apps.count == 1) {
    return apps.firstObject;
  }
  id<FBXCAccessibilityElement> hit = FBActiveAppDetectionPoint.sharedInstance.axElement;
  if (nil != hit) {
    for (id<FBXCAccessibilityElement> a in apps) {
      if (a.processIdentifier == hit.processIdentifier) {
        return a;
      }
    }
  }
  return apps.firstObject ?: FBXCAXClientProxy.sharedClient.systemApplication;
}

+ (NSString *)bundleForPid:(pid_t)pid
{
  static NSMutableDictionary<NSNumber *, NSString *> *cache;
  static dispatch_once_t once;
  dispatch_once(&once, ^{
    cache = [NSMutableDictionary dictionary];
  });
  NSNumber *key = @(pid);
  NSString *hit = cache[key];
  if (nil != hit) {
    return hit;
  }
  XCUIApplication *app = [FBXCAXClientProxy.sharedClient monitoredApplicationWithProcessIdentifier:pid];
  NSString *bid = app.bundleID ?: @"";
  if (bid.length > 0) {
    if (cache.count > 64) {
      [cache removeAllObjects];
    }
    cache[key] = bid;
  }
  return bid;
}

+ (NSString *)frontBundle
{
  id<FBXCAccessibilityElement> el = [self frontElement];
  if (nil == el) {
    return @"";
  }
  return [self bundleForPid:el.processIdentifier];
}

static uint64_t CUAFnvMix(uint64_t h, uint64_t v)
{
  return (h ^ v) * 1099511628211ULL;
}

static uint64_t CUAHashRows(NSString *bundle, NSArray *rows)
{
  uint64_t h = CUAFnvMix(14695981039346656037ULL, (uint64_t)[bundle hash]);
  for (NSArray *r in rows) {
    h = CUAFnvMix(h, (uint64_t)[r[0] hash]);
    h = CUAFnvMix(h, (uint64_t)[r[1] integerValue]);
    h = CUAFnvMix(h, (uint64_t)[r[2] integerValue]);
    h = CUAFnvMix(h, (uint64_t)[r[3] integerValue]);
    h = CUAFnvMix(h, (uint64_t)[r[4] integerValue]);
    h = CUAFnvMix(h, (uint64_t)[r[5] integerValue]);
    h = CUAFnvMix(h, (uint64_t)[r[6] hash]);
    h = CUAFnvMix(h, (uint64_t)[r[7] hash]);
  }
  return h;
}

+ (void)walk:(id<FBXCElementSnapshot>)s parent:(NSInteger)parent depth:(NSInteger)depth width:(CGFloat)W
          rows:(NSMutableArray *)rows state:(NSMutableDictionary *)state
{
  XCUIElementType et = s.elementType;
  if (et == XCUIElementTypeKeyboard) {
    state[@"kb"] = @YES;
    state[@"kbtop"] = @((NSInteger)lround(s.frame.origin.y));
    return;
  }
  CGRect f = s.frame;
  NSInteger here = parent;
  NSString *type = CUAKeptTypeName(et);
  if (nil != type) {
    NSString *label = CUAText(s.label, 300);
    NSString *ident = CUAText(s.identifier, 120);
    NSString *value = CUAText(s.value, 300);
    NSInteger flags = (s.enabled ? 0 : 1) | (s.hasKeyboardFocus ? 2 : 0);
    if (s.hasKeyboardFocus) {
      NSString *ph = CUAText(s.placeholderValue, 120);
      if (ph.length > 0 && [ph isEqualToString:value]) {
        value = @"";
      }
    }
    [rows addObject:@[type, @((NSInteger)lround(f.origin.x)), @((NSInteger)lround(f.origin.y)), @((NSInteger)lround(f.size.width)),
                      @((NSInteger)lround(f.size.height)), @(flags), label, value, [ident isEqualToString:label] ? @"" : ident, @(parent)]];
    here = (NSInteger)rows.count - 1;
    if (et == XCUIElementTypeIcon) {
      return;
    }
  } else if (depth >= 2 && f.size.width >= W * 0.8 && (f.origin.x <= -W * 0.15 || f.origin.x >= W * 0.85)) {
    state[@"moving"] = @YES;
    return;
  }
  for (id<FBXCElementSnapshot> c in s.children) {
    [self walk:c parent:here depth:depth + 1 width:W rows:rows state:state];
  }
}

+ (NSMutableDictionary *)look:(NSMutableDictionary *)t
{
  double t0 = CUANow();
  id<FBXCAccessibilityElement> el = [self frontElement];
  CUAAddMs(t, @"front", t0);
  double t1 = CUANow();
  NSError *error;
  id<FBXCElementSnapshot> snap = [FBXCAXClientProxy.sharedClient snapshotForElement:el attributes:CUAAttributes() inDepth:YES error:&error];
  CUAAddMs(t, @"ax", t1);
  double t2 = CUANow();
  NSMutableDictionary *out = [NSMutableDictionary dictionary];
  out[@"pid"] = @(el.processIdentifier);
  if (nil == snap) {
    out[@"error"] = error.localizedDescription ?: @"no snapshot";
    out[@"sig"] = @"";
    return out;
  }
  NSMutableArray *rows = [NSMutableArray array];
  NSMutableDictionary *state = [NSMutableDictionary dictionary];
  [self walk:snap parent:-1 depth:0 width:snap.frame.size.width rows:rows state:state];
  if (state[@"kbtop"] && [state[@"kbtop"] doubleValue] >= snap.frame.size.height - 1) {
    [state removeObjectsForKeys:@[@"kb", @"kbtop"]];
  }
  out[@"bundle"] = [self bundleForPid:el.processIdentifier];
  out[@"rows"] = rows;
  out[@"kb"] = state[@"kb"] ?: @NO;
  if (state[@"kbtop"]) {
    out[@"kbtop"] = state[@"kbtop"];
  }
  if (state[@"moving"]) {
    out[@"moving"] = @YES;
  }
  NSString *title = @"";
  for (NSArray *r in rows) {
    if ([r[0] isEqualToString:@"NavigationBar"]) {
      title = [r[6] length] > 0 ? r[6] : r[8];
      break;
    }
  }
  out[@"head"] = [NSString stringWithFormat:@"%@|%@", out[@"bundle"], title];
  out[@"size"] = @[@((NSInteger)lround(snap.frame.size.width)), @((NSInteger)lround(snap.frame.size.height))];
  out[@"sig"] = [NSString stringWithFormat:@"%llx", (unsigned long long)CUAHashRows(out[@"bundle"], rows)];
  CUAAddMs(t, @"walk", t2);
  return out;
}

+ (NSMutableDictionary *)lookAfter:(NSDictionary *)a t:(NSMutableDictionary *)t
{
  NSString *prev = a[@"prev"] ?: @"";
  NSString *prevHead = a[@"head"] ?: @"";
  NSString *want = a[@"want"] ?: @"";
  NSString *until = a[@"until"] ?: ([a[@"settle"] boolValue] ? @"settle" : ([a[@"stable"] boolValue] ? @"stable" : @"change"));
  double wait = a[@"wait"] ? [a[@"wait"] doubleValue] : 0.6;
  double gap = a[@"gap"] ? [a[@"gap"] doubleValue] : 0.03;
  double steadyGap = a[@"steady"] ? [a[@"steady"] doubleValue] : 0.1;
  double first = [a[@"first"] doubleValue];
  double minChange = [a[@"min"] doubleValue];
  NSInteger sameReads = a[@"same_reads"] ? [a[@"same_reads"] integerValue] : 3;
  double cap = a[@"cap"] ? [a[@"cap"] doubleValue] : wait + 0.9;
  double t0 = CUANow();
  if (first > 0) {
    CUASpin(first, ^BOOL{ return NO; });
  }
  NSMutableDictionary *seen = nil;
  NSString *last = nil;
  NSString *why = @"timeout";
  NSInteger reads = 0;
  NSMutableString *tl = [NSMutableString string];
  while (YES) {
    double tr = CUANow();
    if (want.length > 0 && CUANow() - t0 <= wait) {
      NSString *fb = [self frontBundle];
      if (![fb isEqualToString:want]) {
        [tl appendFormat:@"%ld+%ldb ", (long)llround((tr - t0) * 1000), (long)llround((CUANow() - tr) * 1000)];
        CUASpin(gap, ^BOOL{ return NO; });
        continue;
      }
    }
    seen = [self look:t];
    reads++;
    NSString *sig = seen[@"sig"];
    BOOL here = want.length == 0 || [seen[@"bundle"] isEqualToString:want];
    BOOL changed = prev.length == 0 || ![sig isEqualToString:prev];
    BOOL nav = here && prevHead.length > 0 && ![seen[@"head"] isEqualToString:prevHead];
    BOOL steady = [sig isEqualToString:last];
    BOOL done = NO;
    if ([until isEqualToString:@"settle"]) {
      done = steady && (changed || reads >= sameReads);
      why = done ? (changed ? @"settled" : @"same") : why;
    } else if ([until isEqualToString:@"arrive"]) {
      done = here && [seen[@"rows"] count] > 0;
      why = done ? @"stable" : why;
    } else if ([until isEqualToString:@"stable"]) {
      done = here && changed && steady;
      why = done ? @"stable" : why;
    } else if (nav) {
      done = YES;
      why = @"nav";
    } else {
      done = here && changed && steady && CUANow() - t0 >= minChange;
      why = done ? @"stable" : why;
    }
    [tl appendFormat:@"%ld+%ld%@ ", (long)llround((tr - t0) * 1000), (long)llround((CUANow() - tr) * 1000),
                     nav ? @"n" : (!here ? @"b" : (changed ? (steady ? @"s" : @"c") : @"="))];
    BOOL candidate = [until isEqualToString:@"settle"] || (here && changed);
    if (done || CUANow() - t0 > (candidate && reads > 1 ? cap : wait)) {
      break;
    }
    last = sig;
    CUASpin(candidate ? steadyGap : gap, ^BOOL{ return NO; });
  }
  if (nil == seen) {
    seen = [self look:t];
    reads++;
  }
  seen[@"reads"] = @(reads);
  seen[@"why"] = why;
  seen[@"tl"] = tl;
  if (prev.length > 0 && [seen[@"sig"] isEqualToString:prev]) {
    seen[@"same"] = @YES;
  }
  return seen;
}

+ (BOOL)synth:(XCPointerEventPath *)path name:(NSString *)name error:(NSError **)error
{
  XCSynthesizedEventRecord *rec = [[XCSynthesizedEventRecord alloc] initWithName:name interfaceOrientation:UIInterfaceOrientationPortrait];
  [rec addPointerEventPath:path];
  return [FBXCTestDaemonsProxy synthesizeEventWithRecord:rec error:error];
}

+ (BOOL)tapAt:(CGPoint)pt hold:(double)hold error:(NSError **)error
{
  XCPointerEventPath *p = [[XCPointerEventPath alloc] initForTouchAtPoint:pt offset:0];
  [p liftUpAtOffset:hold];
  return [self synth:p name:@"cua tap" error:error];
}

+ (BOOL)dragFrom:(CGPoint)a to:(CGPoint)b dur:(double)dur hold:(double)hold error:(NSError **)error
{
  XCPointerEventPath *p = [[XCPointerEventPath alloc] initForTouchAtPoint:a offset:0];
  [p moveToPoint:b atOffset:dur];
  if (hold > 0) {
    [p moveToPoint:b atOffset:dur + hold];
  }
  [p liftUpAtOffset:dur + hold + 0.01];
  return [self synth:p name:@"cua drag" error:error];
}

+ (NSString *)labelAt:(CGPoint)pt
{
  id<FBXCAccessibilityElement> hit = [FBActiveAppDetectionPoint axElementWithPoint:pt];
  if (nil == hit) {
    return nil;
  }
  NSError *error;
  id<FBXCElementSnapshot> s = [FBXCAXClientProxy.sharedClient snapshotForElement:hit attributes:CUAAttributes() inDepth:NO error:&error];
  return nil == s ? nil : CUAText(s.label, 300);
}

+ (NSDictionary *)trace:(NSDictionary *)a
{
  double dur = [a[@"dur"] doubleValue] ?: 1.0;
  XCPointerEventPath *p = [[XCPointerEventPath alloc] initForTouchAtPoint:CGPointMake([a[@"x"] doubleValue], [a[@"y"] doubleValue]) offset:0];
  [p liftUpAtOffset:[a[@"hold"] doubleValue] ?: 0.05];
  XCSynthesizedEventRecord *rec = [[XCSynthesizedEventRecord alloc] initWithName:@"cua trace" interfaceOrientation:UIInterfaceOrientationPortrait];
  [rec addPointerEventPath:p];
  __block double doneAt = 0;
  double ts = CUANow();
  [[XCUIDevice.sharedDevice eventSynthesizer] synthesizeEvent:rec completion:(id)^(BOOL result, NSError *error) {
    doneAt = CUANow();
  }];
  NSMutableArray *timeline = [NSMutableArray array];
  while (CUANow() - ts < dur) {
    double tp = CUANow();
    NSMutableDictionary *tt = [NSMutableDictionary dictionary];
    NSDictionary *seen = [self look:tt];
    NSArray *rows = seen[@"rows"] ?: @[];
    NSString *first = @"";
    for (NSArray *r in rows) {
      if ([r[0] isEqualToString:@"StaticText"] && [r[6] length] > 0) {
        first = r[6];
        break;
      }
    }
    [timeline addObject:@[@((NSInteger)llround((tp - ts) * 1000)), @((NSInteger)llround((CUANow() - tp) * 1000)),
                          @([rows description].hash % 1000000), @(rows.count), first]];
    CUASpin(0.005, ^BOOL{ return NO; });
  }
  return @{@"synth_ms": doneAt > 0 ? @((NSInteger)llround((doneAt - ts) * 1000)) : [NSNull null], @"timeline": timeline};
}


+ (BOOL)focused:(NSDictionary *)seen
{
  for (NSArray *r in seen[@"rows"]) {
    if (([r[5] integerValue] & 2) != 0) {
      return YES;
    }
  }
  return NO;
}

+ (BOOL)typeInto:(NSDictionary *)a t:(NSMutableDictionary *)t error:(NSError **)error
{
  BOOL ok = YES;
  if (a[@"x"]) {
    ok = [self tapAt:CGPointMake([a[@"x"] doubleValue], [a[@"y"] doubleValue]) hold:0.05 error:error];
  }
  double t0 = CUANow();
  double kbWait = [a[@"kb_wait"] doubleValue] ?: 1.5;
  NSInteger reads = 0;
  BOOL retapped = NO;
  NSDictionary *seen = nil;
  while (ok) {
    seen = [self look:t];
    reads++;
    if ([seen[@"kb"] boolValue]) {
      break;
    }
    if (CUANow() - t0 > kbWait) {
      if (retapped || !a[@"x"] || [self focused:seen]) {
        break;
      }
      retapped = YES;
      t0 = CUANow();
      ok = [self tapAt:CGPointMake([a[@"x"] doubleValue], [a[@"y"] doubleValue]) hold:0.05 error:error];
    }
    CUASpin(0.02, ^BOOL{ return NO; });
  }
  if (retapped) {
    t[@"retap"] = @1;
  }
  t[@"kb"] = CUAMs(t0);
  t[@"kb_reads"] = @(reads);
  if (ok && ![seen[@"kb"] boolValue]) {
    if (![self focused:seen]) {
      t[@"no_kb"] = @YES;
      return YES;
    }
    t[@"focus_only"] = @YES;
  }
  NSString *before = @"";
  for (NSArray *r in seen[@"rows"]) {
    if (([r[5] integerValue] & 2) != 0) {
      before = r[7];
    }
  }
  t[@"before"] = before;
  NSUInteger back = ok && [a[@"clear"] boolValue] ? before.length : 0;
  double t1 = CUANow();
  if (ok && back > 0) {
    ok = FBTypeText([@"" stringByPaddingToLength:back withString:@"\b" startingAtIndex:0], 60, error);
  }
  NSString *text = a[@"text"] ?: @"";
  if (ok && text.length > 0) {
    ok = FBTypeText(text, [a[@"freq"] unsignedIntegerValue] ?: 240, error);
  }
  t[@"keys"] = CUAMs(t1);
  return ok;
}

+ (id<FBResponsePayload>)handle:(FBRouteRequest *)request
{
  double t0 = CUANow();
  NSDictionary *a = request.arguments;
  NSString *op = a[@"do"] ?: @"look";
  if ([op isEqualToString:@"fire"] && a[@"x2"]) {
    NSError *err;
    [self dragFrom:CGPointMake([a[@"x"] doubleValue], [a[@"y"] doubleValue]) to:CGPointMake([a[@"x2"] doubleValue], [a[@"y2"] doubleValue])
               dur:[a[@"dur"] doubleValue] ?: 0.25 hold:[a[@"hold"] doubleValue] error:&err];
    return FBResponseWithObject(@{@"fired": @YES});
  }
  if ([op isEqualToString:@"fire"]) {
    XCPointerEventPath *p = [[XCPointerEventPath alloc] initForTouchAtPoint:CGPointMake([a[@"x"] doubleValue], [a[@"y"] doubleValue]) offset:0];
    double dur = [a[@"dur"] doubleValue];
    if (a[@"x2"]) {
      [p moveToPoint:CGPointMake([a[@"x2"] doubleValue], [a[@"y2"] doubleValue]) atOffset:dur];
      dur += [a[@"hold"] doubleValue];
      [p moveToPoint:CGPointMake([a[@"x2"] doubleValue], [a[@"y2"] doubleValue]) atOffset:dur];
    }
    [p liftUpAtOffset:dur + 0.05];
    XCSynthesizedEventRecord *rec = [[XCSynthesizedEventRecord alloc] initWithName:@"cua fire" interfaceOrientation:UIInterfaceOrientationPortrait];
    [rec addPointerEventPath:p];
    [[XCUIDevice.sharedDevice eventSynthesizer] synthesizeEvent:rec completion:(id)^(BOOL result, NSError *err) {}];
    return FBResponseWithObject(@{@"fired": @YES});
  }
  if ([op isEqualToString:@"trace"]) {
    return FBResponseWithObject([self trace:a]);
  }
  NSMutableDictionary *t = [NSMutableDictionary dictionary];
  NSMutableDictionary *res = [NSMutableDictionary dictionary];
  static dispatch_once_t cfgOnce;
  dispatch_once(&cfgOnce, ^{
    FBConfiguration.sharedInstance.waitForIdleTimeout = 0;
    FBConfiguration.sharedInstance.animationCoolOffTimeout = 0;
    FBConfiguration.sharedInstance.snapshotMaxDepth = 25;
  });
  NSError *error;
  BOOL ok = YES;
  double ta = CUANow();
  if ([op isEqualToString:@"tap"]) {
    CGPoint pt = CGPointMake([a[@"x"] doubleValue], [a[@"y"] doubleValue]);
    NSString *expect = a[@"expect"];
    if (expect.length > 0) {
      double tv = CUANow();
      NSString *got = [self labelAt:pt];
      t[@"verify"] = CUAMs(tv);
      if (nil != got && got.length > 0 && ![got containsString:expect] && ![expect containsString:got]) {
        res[@"moved"] = got;
        ok = NO;
      }
    }
    if (ok) {
      ok = [self tapAt:pt hold:[a[@"hold"] doubleValue] ?: 0.05 error:&error];
    }
  } else if ([op isEqualToString:@"drag"]) {
    NSArray *f = a[@"from"], *to = a[@"to"];
    ok = [self dragFrom:CGPointMake([f[0] doubleValue], [f[1] doubleValue]) to:CGPointMake([to[0] doubleValue], [to[1] doubleValue])
                    dur:[a[@"dur"] doubleValue] ?: 0.25 hold:[a[@"hold"] doubleValue] error:&error];
  } else if ([op isEqualToString:@"type"]) {
    ok = [self typeInto:a t:t error:&error];
  } else if ([op isEqualToString:@"open"]) {
    [[[XCUIApplication alloc] initWithBundleIdentifier:a[@"bundle"]] activate];
  } else if ([op isEqualToString:@"home"]) {
    if (![[self frontBundle] isEqualToString:@"com.apple.springboard"]) {
      ok = [XCUIDevice.sharedDevice fb_goToHomescreenWithError:&error];
    }
  } else if (![op isEqualToString:@"look"]) {
    return FBResponseWithObject(@{@"error": [NSString stringWithFormat:@"unknown op %@", op]});
  }
  t[@"act"] = CUAMs(ta);
  if (!ok) {
    res[@"error"] = error.localizedDescription ?: (res[@"moved"] ? @"target moved" : @"action failed");
  }
  if (![a[@"look"] isEqual:@NO]) {
    [res addEntriesFromDictionary:[self lookAfter:a t:t]];
  }
  t[@"total"] = CUAMs(t0);
  res[@"t"] = t;
  return FBResponseWithObject(res);
}

@end
