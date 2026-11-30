#import <Foundation/Foundation.h>

NSString *const kCartTotalKey = @"cartTotal";
NSString *const kCartDidUpdateNotification = @"CartDidUpdateNotification";

@interface Cart : NSObject <NSCoding>
@property (nonatomic, strong) NSMutableArray<NSNumber *> *items;
@property (nonatomic, assign) double total;
@property (nonatomic, copy) NSString *profileName;
@end

@implementation Cart

// MARK: - asymmetric_round_trip: encode/decode key mismatch

- (void)encodeWithCoder:(NSCoder *)aCoder {
    [aCoder encodeObject:self.items forKey:@"cartItems"];
    // SEEDED: asymmetric_round_trip -- encodes under "cartItems"; initWithCoder: decodes "items"
}

- (instancetype)initWithCoder:(NSCoder *)aDecoder {
    self = [super init];
    if (self) {
        self.items = [aDecoder decodeObjectForKey:@"items"];
    }
    return self;
}

// MARK: - lost_data: early return skips persist

- (void)updateProfileName:(NSString *)name {
    self.profileName = name;
    if (name.length == 0) {
        return;
        // SEEDED: lost_data -- profileName already changed in memory, but returning here skips the
        // persist call below, so the new name never reaches disk
    }
    [[NSUserDefaults standardUserDefaults] setObject:name forKey:@"profileName"];
}

// CONTROL: lost_data -- persist runs before the early return can skip it
- (void)updateProfileNameSafely:(NSString *)name {
    self.profileName = name;
    [[NSUserDefaults standardUserDefaults] setObject:name forKey:@"profileName"];
    if (name.length == 0) {
        return;
    }
}

// MARK: - stale_state: derived total not recomputed

- (void)addItemWithoutUpdatingTotal:(double)price {
    [self.items addObject:@(price)];
    // SEEDED: stale_state -- items changed but total, a cached sum of items, is never recomputed
}

// CONTROL: stale_state -- total is recomputed whenever items changes
- (void)addItemAndUpdateTotal:(double)price {
    [self.items addObject:@(price)];
    self.total += price;
}

// MARK: - boundaries: off-by-one on an empty array

- (double)lastItemPrice {
    NSNumber *price = self.items[self.items.count];
    // SEEDED: boundaries -- valid indices are 0..<count; this reads one past the end
    // and crashes outright when items is empty (count == 0)
    return price.doubleValue;
}

// CONTROL: boundaries -- guards the empty case and reads the last valid index
- (double)lastItemPriceSafe {
    if (self.items.count == 0) {
        return 0;
    }
    NSNumber *price = self.items[self.items.count - 1];
    return price.doubleValue;
}

// MARK: - persisted key and notification access (not a seeded bug; exercised by the fixture test)

- (void)saveTotal {
    [[NSUserDefaults standardUserDefaults] setObject:@(self.total) forKey:kCartTotalKey];
}

- (void)loadTotal {
    self.total = [[[NSUserDefaults standardUserDefaults] objectForKey:kCartTotalKey] doubleValue];
}

- (void)notifyUpdated {
    [[NSNotificationCenter defaultCenter] postNotificationName:kCartDidUpdateNotification object:self];
}

- (void)observeUpdated {
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(handleCartUpdate:) name:kCartDidUpdateNotification object:nil];
}

- (void)handleCartUpdate:(NSNotification *)note {
    [self loadTotal];
}

@end

// CONTROL: asymmetric_round_trip -- matching keys on both sides

@interface CartSafe : NSObject <NSCoding>
@property (nonatomic, strong) NSMutableArray<NSNumber *> *items;
@end

@implementation CartSafe

- (void)encodeWithCoder:(NSCoder *)aCoder {
    [aCoder encodeObject:self.items forKey:@"items"];
}

- (instancetype)initWithCoder:(NSCoder *)aDecoder {
    self = [super init];
    if (self) {
        self.items = [aDecoder decodeObjectForKey:@"items"];
    }
    return self;
}

@end
