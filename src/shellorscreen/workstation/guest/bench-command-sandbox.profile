# AppArmor is the small r23 delta that closes the three /proc routes from the
# command line to the screen side.  The command line keeps ordinary process
# inspection (stat/status/comm, signals and files) but cannot follow another
# process into its root, read its argv/environment, or recover the session's
# Xauthority/AT-SPI paths through that root.
#
# The broad allow rules preserve the r22 same-user shell.  The explicit denies
# take precedence over them and apply to every child of bench-cmd-exec.
profile bench-command-sandbox flags=(attach_disconnected,mediate_deleted) {
    network,
    unix,
    capability,
    mount,
    umount,
    signal,
    /** rwkrix,

    deny /proc/*/root rwx,
    deny /proc/*/root/** rwx,
}
