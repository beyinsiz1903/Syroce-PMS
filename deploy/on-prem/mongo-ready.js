const admin = db.getSiblingDB("admin");
try {
    admin.auth("localadmin", process.env.MONGO_INITDB_ROOT_PASSWORD);
    const hello = admin.runCommand({ hello: 1 });
    if (hello.isreplicaset === true && !hello.setName) {
        const result = admin.runCommand({
            replSetInitiate: { _id: "hotel", members: [{ _id: 0, host: "mongo:27017" }] }
        });
        if (!result.ok && result.codeName !== "AlreadyInitialized") quit(1);
        quit(1);
    }
    quit(hello.setName === "hotel" && hello.isWritablePrimary ? 0 : 1);
} catch (err) {
    quit(1);
}
