import glob, time, sys
quiet = 0
while quiet < 6:                      # 6 checks x 30 s with both queues empty
    busy = glob.glob("A:/in_progress/*.json") + glob.glob("A:/pending/*.json")
    quiet = 0 if busy else quiet + 1
    time.sleep(30)
print("idle")
