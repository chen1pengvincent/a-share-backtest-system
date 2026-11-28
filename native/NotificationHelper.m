#import <AppKit/AppKit.h>
#import <UserNotifications/UserNotifications.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

static NSString *const Schema = @"lqw-native-notification-1";
static NSString *const BundleID = @"local.quant.workbench.notifications";

static NSString *Setting(UNNotificationSetting value) {
    switch (value) {
        case UNNotificationSettingEnabled: return @"enabled";
        case UNNotificationSettingDisabled: return @"disabled";
        case UNNotificationSettingNotSupported: return @"not_supported";
    }
    return @"unknown";
}

static NSString *Authorization(UNAuthorizationStatus value) {
    switch (value) {
        case UNAuthorizationStatusNotDetermined: return @"not_determined";
        case UNAuthorizationStatusDenied: return @"denied";
        case UNAuthorizationStatusAuthorized: return @"authorized";
        case UNAuthorizationStatusProvisional: return @"provisional";
    }
    return @"unknown";
}

static NSString *AlertStyleName(UNAlertStyle value) {
    switch (value) {
        case UNAlertStyleNone: return @"none";
        case UNAlertStyleBanner: return @"banner";
        case UNAlertStyleAlert: return @"alert";
    }
    return @"unknown";
}

static BOOL Matches(id value, NSString *pattern) {
    if (![value isKindOfClass:[NSString class]]) return NO;
    NSRegularExpression *expression = [NSRegularExpression regularExpressionWithPattern:pattern options:0 error:nil];
    NSTextCheckingResult *match = [expression firstMatchInString:value options:0 range:NSMakeRange(0, [value length])];
    return match && NSEqualRanges(match.range, NSMakeRange(0, [value length]));
}

@interface NotificationDelegate : NSObject <NSApplicationDelegate, UNUserNotificationCenterDelegate>
@property NSDictionary *request;
@property NSString *responsePath;
@property NSMutableDictionary *report;
@property BOOL finished;
@end

@implementation NotificationDelegate
- (void)finish:(NSString *)status error:(NSError *)error {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self.finished) return;
        self.finished = YES;
        self.report[@"status"] = status;
        self.report[@"request_accepted"] = @([status isEqualToString:@"request_accepted_delivery_unknown"]);
        if (error) self.report[@"error"] = @{@"domain": error.domain, @"code": @(error.code)};
        NSData *data = [NSJSONSerialization dataWithJSONObject:self.report options:0 error:nil];
        int output = open(self.responsePath.fileSystemRepresentation, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
        if (output >= 0 && data) {
            const char *bytes = data.bytes;
            NSUInteger written = 0;
            while (written < data.length) {
                ssize_t count = write(output, bytes + written, data.length - written);
                if (count <= 0) break;
                written += (NSUInteger)count;
            }
            fsync(output);
        }
        if (output >= 0) close(output);
        [NSApp terminate:nil];
    });
}

- (void)recordSettings:(UNNotificationSettings *)settings {
    self.report[@"authorization"] = Authorization(settings.authorizationStatus);
    self.report[@"alert_setting"] = Setting(settings.alertSetting);
    self.report[@"sound_setting"] = Setting(settings.soundSetting);
    self.report[@"notification_center_setting"] = Setting(settings.notificationCenterSetting);
    self.report[@"alert_style"] = AlertStyleName(settings.alertStyle);
}

- (void)readSettingsAndAct:(BOOL)afterAuthorization {
    [[UNUserNotificationCenter currentNotificationCenter] getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *settings) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (self.finished) return;
            [self recordSettings:settings];
            NSString *action = self.request[@"action"];
            if ([action isEqualToString:@"status"]) {
                [self finish:@"settings_read" error:nil];
            } else if (afterAuthorization) {
                NSString *status = settings.authorizationStatus == UNAuthorizationStatusAuthorized ? @"authorization_granted" :
                    (settings.authorizationStatus == UNAuthorizationStatusDenied ? @"authorization_denied" : @"authorization_unknown");
                [self finish:status error:nil];
            } else if ([action isEqualToString:@"send"]) {
                if (settings.authorizationStatus == UNAuthorizationStatusNotDetermined) {
                    [self finish:@"authorization_required" error:nil];
                } else if (settings.authorizationStatus == UNAuthorizationStatusDenied) {
                    [self finish:@"authorization_denied" error:nil];
                } else if (settings.authorizationStatus == UNAuthorizationStatusProvisional ||
                           (settings.authorizationStatus == UNAuthorizationStatusAuthorized &&
                            (settings.alertSetting != UNNotificationSettingEnabled || settings.alertStyle == UNAlertStyleNone))) {
                    [self finish:@"alerts_disabled" error:nil];
                } else if (settings.authorizationStatus != UNAuthorizationStatusAuthorized) {
                    [self finish:@"authorization_unknown" error:nil];
                } else {
                    UNMutableNotificationContent *content = [UNMutableNotificationContent new];
                    content.title = self.request[@"title"];
                    content.body = self.request[@"body"];
                    if (settings.soundSetting == UNNotificationSettingEnabled) content.sound = [UNNotificationSound defaultSound];
                    // The helper normally exits before this fires. The OS owns
                    // delivery, which still must not be reported as confirmed.
                    UNTimeIntervalNotificationTrigger *trigger = [UNTimeIntervalNotificationTrigger triggerWithTimeInterval:1 repeats:NO];
                    UNNotificationRequest *notification = [UNNotificationRequest requestWithIdentifier:self.request[@"request_id"] content:content trigger:trigger];
                    [[UNUserNotificationCenter currentNotificationCenter] addNotificationRequest:notification withCompletionHandler:^(NSError *error) {
                        [self finish:error ? @"request_failed" : @"request_accepted_delivery_unknown" error:error];
                    }];
                }
            }
        });
    }];
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    (void)notification;
    self.report = [@{@"schema_version": Schema, @"bundle_id": BundleID, @"action": self.request[@"action"],
        @"request_id": self.request[@"request_id"], @"request_nonce": self.request[@"request_nonce"],
        @"authorization": @"unknown", @"alert_setting": @"unknown", @"sound_setting": @"unknown",
        @"notification_center_setting": @"unknown", @"alert_style": @"unknown", @"request_accepted": @NO,
        @"delivery_confirmed": @NO, @"status": @"request_failed"} mutableCopy];
    NSBundle *bundle = NSBundle.mainBundle;
    if (![bundle.bundleIdentifier isEqualToString:BundleID] || ![bundle.bundleURL.pathExtension isEqualToString:@"app"] ||
        ![bundle.executableURL.lastPathComponent isEqualToString:@"LocalQuantNotifications"]) {
        [self finish:@"helper_identity_invalid" error:nil];
        return;
    }
    UNUserNotificationCenter.currentNotificationCenter.delegate = self;
    BOOL authorize = [self.request[@"action"] isEqualToString:@"authorize"];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)((authorize ? 45 : 8) * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        [self finish:@"timeout" error:nil];
    });
    if (authorize) {
        [NSApp activateIgnoringOtherApps:YES];
        [UNUserNotificationCenter.currentNotificationCenter requestAuthorizationWithOptions:(UNAuthorizationOptionAlert | UNAuthorizationOptionSound) completionHandler:^(BOOL granted, NSError *error) {
            (void)granted;
            if (error) [self finish:@"request_failed" error:error];
            else [self readSettingsAndAct:YES];
        }];
    } else {
        [self readSettingsAndAct:NO];
    }
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center willPresentNotification:(UNNotification *)notification withCompletionHandler:(void (^)(UNNotificationPresentationOptions))completionHandler {
    (void)center; (void)notification;
    completionHandler(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList | UNNotificationPresentationOptionSound);
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        NSString *requestPath = nil, *responsePath = nil;
        for (int index = 1; index + 1 < argc; index += 2) {
            NSString *key = @(argv[index]), *value = @(argv[index + 1]);
            if ([key isEqualToString:@"--request"] && !requestPath) requestPath = value;
            else if ([key isEqualToString:@"--response"] && !responsePath) responsePath = value;
            else return 2;
        }
        if (argc != 5 || !requestPath.isAbsolutePath || !responsePath.isAbsolutePath ||
            ![requestPath.stringByDeletingLastPathComponent isEqualToString:responsePath.stringByDeletingLastPathComponent]) return 2;
        struct stat parent;
        if (lstat(requestPath.stringByDeletingLastPathComponent.fileSystemRepresentation, &parent) ||
            !S_ISDIR(parent.st_mode) || parent.st_uid != getuid() || (parent.st_mode & 077)) return 2;
        int input = open(requestPath.fileSystemRepresentation, O_RDONLY | O_NOFOLLOW);
        struct stat metadata;
        if (input < 0 || fstat(input, &metadata) || !S_ISREG(metadata.st_mode) || metadata.st_uid != getuid() ||
            (metadata.st_mode & 077) || metadata.st_size <= 0 || metadata.st_size > 65536) {
            if (input >= 0) close(input);
            return 2;
        }
        NSMutableData *data = [NSMutableData dataWithLength:(NSUInteger)metadata.st_size];
        ssize_t length = read(input, data.mutableBytes, data.length);
        close(input);
        if (length != metadata.st_size) return 2;
        NSDictionary *request = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
        NSSet *keys = [NSSet setWithArray:@[@"schema_version", @"action", @"request_id", @"request_nonce", @"title", @"body"]];
        if (![request isKindOfClass:[NSDictionary class]] || ![[NSSet setWithArray:request.allKeys] isEqualToSet:keys] ||
            ![request[@"schema_version"] isEqual:Schema] || ![@[@"status", @"authorize", @"send"] containsObject:request[@"action"]] ||
            !Matches(request[@"request_id"], @"[A-Za-z0-9_.-]{1,256}") || !Matches(request[@"request_nonce"], @"[a-f0-9]{32}") ||
            ![request[@"title"] isKindOfClass:[NSString class]] || [request[@"title"] length] > 128 ||
            ![request[@"body"] isKindOfClass:[NSString class]] || [request[@"body"] length] > 8192) return 2;
        NSApplication *application = NSApplication.sharedApplication;
        [application setActivationPolicy:NSApplicationActivationPolicyAccessory];
        __attribute__((objc_precise_lifetime)) NotificationDelegate *delegate = [NotificationDelegate new];
        delegate.request = request;
        delegate.responsePath = responsePath;
        application.delegate = delegate;
        [application run];
    }
    return 0;
}
