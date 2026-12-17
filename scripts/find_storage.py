"""Virtual per-AVD persistence for the signed FindDevice storage client."""
import hashlib

SERVICE = 'vendor.xiaomi.hardware.aidl.mtdservice.IMTService/default'
CONTEXT = (SERVICE + ' u:object_r:fdpp_service:s0\n').encode()
CONTEXT_PATH = 'etc/selinux/vendor_service_contexts'
ORIGINAL = 'a132b8acb737afefc1d1e086a6d133d7f4a1108a988c372d0431eb7e6aac50c3'


def build_vendor(source, destination, work):
    from build_image import erofs
    from erofs_image import build
    data = erofs(source, '/' + CONTEXT_PATH)
    if hashlib.sha256(data).hexdigest() != ORIGINAL:
        raise RuntimeError('Unexpected ranchu service context table.')
    build(destination, [('', source)], work,
          {CONTEXT_PATH: (data + CONTEXT, 0o644, 'u:object_r:vendor_service_contexts_file:s0')},
          preserve_replacement_metadata=True)
    if erofs(destination, '/' + CONTEXT_PATH) != data + CONTEXT:
        raise RuntimeError('Virtual storage service context verification failed.')


JAVA_SOURCE = r'''package io.github.hyperosavd;

import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.RemoteException;
import android.util.AtomicFile;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.file.Files;

public final class FindStorage extends Binder {
    static final String DESCRIPTOR = "vendor.xiaomi.hardware.aidl.mtdservice.IMTService";
    static final String NAME = DESCRIPTOR + "/default";
    static final File DIR = new File("/data/adb/hyperos-avd-core/find-storage");
    static final int MAX = 65536;
    static final int MISSING = 41;
    static final int ERROR = -1;

    FindStorage() { attachInterface(null, DESCRIPTOR); }

    @Override protected synchronized boolean onTransact(int code, Parcel data, Parcel reply, int flags)
            throws RemoteException {
        if (code == INTERFACE_TRANSACTION) return super.onTransact(code, data, reply, flags);
        if (code < 19 || code > 21 || flags != 0 || reply == null) return false;
        if (Binder.getCallingUid() != 6110) throw new SecurityException("Unexpected storage client");
        data.enforceInterface(DESCRIPTOR);
        int namespace = data.readInt();
        String key = data.readString();
        byte[] value = code == 21 ? data.createByteArray() : null;
        int length = code == 21 ? data.readInt() : 0;
        if (namespace != 0 || data.dataAvail() != 0 || key == null ||
                !key.matches("st|dc|tp") || (code == 21 &&
                (value == null || length != value.length || length > MAX))) return false;

        int result = ERROR;
        File file = new File(DIR, key);
        AtomicFile record = new AtomicFile(file);
        try {
            if (Files.isSymbolicLink(file.toPath()) || !DIR.isDirectory() ||
                    Files.isSymbolicLink(DIR.toPath())) return false;
            if (code == 19) {
                if (!file.exists()) result = MISSING;
                else if (file.isFile() && file.length() <= MAX) {
                    value = record.readFully();
                    result = 0;
                }
            } else if (code == 20) {
                record.delete();
                if (!file.exists()) result = 0;
            } else {
                FileOutputStream out = record.startWrite();
                try {
                    out.write(value);
                    out.getFD().sync();
                    record.finishWrite(out);
                    if (java.util.Arrays.equals(value, record.readFully())) result = 0;
                } catch (Exception e) {
                    record.failWrite(out);
                }
            }
        } catch (Exception e) {
            result = ERROR;
        }
        reply.writeNoException();
        if (code == 19) {
            reply.writeInt(1);
            int start = reply.dataPosition();
            reply.writeInt(0);
            reply.writeInt(result);
            reply.writeByteArray(value);
            int end = reply.dataPosition();
            reply.setDataPosition(start);
            reply.writeInt(end - start);
            reply.setDataPosition(end);
        } else reply.writeInt(result);
        return true;
    }

    static boolean enabled() throws Exception {
        File module = new File("/data/adb/modules/hyperos_avd_native_compat");
        if (!module.isDirectory() || new File(module, "disable").exists()
                || new File(module, "remove").exists()
                || new File("/data/adb/modules_update", module.getName()).exists()) return false;
        return !Files.readAllLines(new File(module, "features.disabled").toPath()).contains("finddevice");
    }

    static String property(String key) throws Exception {
        return (String) Class.forName("android.os.SystemProperties")
                .getMethod("get", String.class).invoke(null, key);
    }

    static IBinder lookup() throws Exception {
        return (IBinder) Class.forName("android.os.ServiceManager")
                .getMethod("checkService", String.class).invoke(null, NAME);
    }

    public static void main(String[] args) throws Exception {
        if (!"1".equals(property("ro.boot.qemu")) || !"ranchu".equals(property("ro.boot.hardware"))
                || !"arm64-v8a".equals(property("ro.product.cpu.abi")) || !enabled()
                || lookup() != null) return;
        FindStorage service = new FindStorage();
        Class.forName("android.os.ServiceManager").getMethod("addService", String.class, IBinder.class)
                .invoke(null, NAME, service);
        if (lookup() != service) throw new IllegalStateException("Registration failed");
        System.out.println("Ready");
        while (enabled() && lookup() == service) Thread.sleep(15000);
    }
}
'''
SOURCE_SHA256 = 'c5806899dcc59f89ba2734cad1cb048256fb7cb744949d00614ae76eac2ef603'
JAR_SHA256 = 'eb96a57e4a1ccf386294e8d3aa6a74bfd8563af4509a738910c2632b2e52b5dc'
JAR_HEX = (
    "504b0304140000000800000021005de9b2a30b0c00008c1500000b000000636c61737365732e64657895980d6c1c4715"
    "c7dfdca77ddfbe3bd7f6c5762e97a47112fbcece39ee3976201f4e8aeb73e2da499a382d617dbbb637bedb3defee39b6"
    "1ada502225420515045591aaaa082151a90289b495684355f12151406a410851fa818a84aa0a2108450824a4f29fd9bd"
    "cb990212b67e7e6fde7cbd79f36676bdb2b21e18cc17e8e8cb6f7cf55befbf74ee33edbf7b7e67f50bd1ab7fbc56597f"
    "ead6d38fb613558968fdcc709c9c9f9b4994c9b66f03332ea25ec85f42fa21c73d44c3901624834cfa88ce4661837c3a"
    "44f42af81b88858912a007ec044360041c0427c12c380dce82fb8104d6c0a3e01be045f06bf001884688f2e02878006c"
    "80c7c0d7c18be06d700bc4e0c70e500045b00c1e065f01cf8097c02be055f01af815f803f0c5885a4118b4817690023d"
    "6007e8030360081c03f340070f82c7c10df032780dbc0dde037f07ee368c07ba4006ec0507c131300dce821570095c05"
    "9f075f025f03df0437c04df043f073f006781fdc02ff001f8216ec5c1274810ce8077c378f806970062c808be032f81c"
    "780a7c1bbc00be0f7e067e017e03dee5e325b047e00c580455f0080860bf830021232c8f303df1c449f03c004827ba03"
    "74804ed00552600be8063d64e7d2569076f22b03b6831d6027b813ec02599007778102180507c8f6a1fec37d618e8e94"
    "2377931e6cd2438e8e54a208f725644beeff8e905d9f686a93686ac3d7d3efb4e96c6ac3d7351cb2fddce2d8738e3e0e"
    "fba0a34f40dfe7e845e8438e7eaac97e7f935d6ed2bb9bda949bec56937e3964c7a9dbf161d8d1afc2bedfd11f6bd2bb"
    "9b74eeff88a33fe1acb1c719a71551f0091910e7be15b438b2cf91bb9d767b88ef7f983e09e9c2285e2189ee15b2931e"
    "80f462e42342e21c3b7242c8047dc229cb42fa4911324c17856c27cb29d7840cd11af1bb2826faf8513e26649ca61c79"
    "42c81e2a09e9a1b2f03304cd965e21a3f471213be86e215d342fe41d745e48dbef56acfa53c4f3ae4df40bc05f5b261d"
    "d941f708e9a7534ef98c23ef1392d1392103a413cfcb10692227dd342b643b9922a7127441e4a7974e0ad94a73c4cf99"
    "3d5fdc91099caa492153743ff13317a11591a73e3a4dfcec6da1b342066981f819ec16ed53d00e3bfbd6e6ec0f39e5ab"
    "38bc43a004788cf839fa72d03e9b291aa7d5589ff034deb6bdad97e2ae6e7782a6ddcc95721d226d7037a5598852ccc0"
    "5db915ab0db1b84b1bcc09eb568cd5d618f3498cc9d794412c528c5135dd8df569b1348f0f2bb0e39461a8711da7eae0"
    "16622e2dd68bf1026c948d3a358b1fa9e917355a8cdf292157caed428b1e1a6ab4283037f575d9bd8b8ddedbb99f58d7"
    "9058578a4d9391cec39700fd16574a14d18e3a7bc1f3f119f8bd0d174d4f6b928e9f3a71211f0892fe808b9ef96920d0"
    "db1a0d8403bb29c612d893381b0e8459c2d54e237b5ad968d8cf46431e9c13375b153755209c70bfd3913f788b52e155"
    "d2d23e7a13befbb15781b0166be1d9e1ceeff1c3e6e6baa7cf15f7d865d1c6dbe762eda3e1d751f6f0727034f8132ab8"
    "7f4ca96005a30dd00dd80ac15728bf274c05cf4dda36957ffebbd41e6474d7f3dc8f1b3cfac1002d849988c59bee4cd8"
    "8f7d08d3f728fe171e17eec16a6c10fb15708fba5768c1cdc40ef172c15d72cadb51beddaee0468c4fe703db89473d28"
    "7ae25cbb7653dfa416db262c05f7046a33d083de0e3fbfb787825eff787014d636647f28e87f8ec5fb8612ee24e50f84"
    "618d50b83e1ed6b993509bd16271d1564bdf89d3aec5760a7fb5d80ef8a1a5635885339a7b35bd0f77218f869bf7f486"
    "dd5a3a8afa3e2f768c85b1a35a2cc4737a4b3e9041df20dd8485df2e81002f750b5b3ffe06a858af096be9567a96be88"
    "1de7b5cf122fbf457d1ebb2d9e6eadd1201f3f1388634f0610d9bdf422ed429670a248017ea77ab0fa5e713f32f19e75"
    "1adeff489ce5169e7f28b9e93d71bf326a67fc8c321eef87a3bf67f8f30e0b897b908933f541d07e96a6e8e0ff38a733"
    "8d731a67fc947a905bfc8cc63c21cf564f82da3c2ee74ef867d07ec6da67949c33aa62b608e6b3e7e40f0adea61ae37d"
    "b05264b736d84e2e1669f8e5419bebdc2fcf32fc4a8919536297fae910053c05cf83a85b6aaa939aea2aa8539bea3ed6"
    "54778156c55399ebe7a0f3b78d1074e4e0bd194f2bbc4aa2d7a67b6bdbe678c4e3ddc8583b32639b6fb0f456dc92b76f"
    "306774ca1feac66dea439bbdf0641722e2f880779308dd6ed502eb130756d359b4e8fb5384329e183ce94714f7c0a75d"
    "9e089e919177195e8cefa5c83a4b45af7dc83ac3d4c96f48eaf9cec13f5f9b9f9aba76ed072cd1d6bb7e9eb5479f1b78"
    "9cb545a70e4e8d5f2f8eaf8fbfb0a5f7904bed71b5f7f76e1d1f1f9f12a08beb74bf6bbdffb3593ac7f8f86d61dc5f11"
    "3ca12254828175475932ba3ecfb646a7d475168fa61e11b751c2d9f336dcd32e51ee1576fe9e537faf620e2e91b709fb"
    "1673ca01a71c72ca09a7dce3f44993fd3c21718fdab6fab3a707bfbb72b2644939495ec82d6f5415433707a43579a0a4"
    "1b4a6e51d5e401d3d20d6949a1bdb71b5674b95656cc7a870be87041932c754db950d22b55c9a2ce8f34be50abc2a410"
    "1ba296f15259d554eb63e41bb76560e2d8dcd1d9c999532767c93d31394bde63b3b3d063c7e1c19ced40f6a2b426119b"
    "24760fb122b98a457217f127519434d9d05539a79bb92368af1863946c364ed6ad1d9bac939aa5188b524919db3cc68c"
    "649494f21875371b67958a6e29c7d64b4ad552756d8cba1ab5354b2de70e5b7a452d1d57cb182d5594a5f29aba929334"
    "4db724de3e776ad9d02f99639429aa7a6e49b5966b8d78237ab9a6758e51a4c8979a43437bbcce4de509c52c196a158d"
    "f94ccd35276b56b566cd59862255c6a8bd513763a85ac3dc669bcb92b6943b5a964cb3d152989a56b8adc93c592e2b4b"
    "52790eab690e42bca9c9c9858b4ac91aa39e26db9c52aa19aab5f15fbac027555bfa37db86692995cd36044f91e4c672"
    "85cd5016cb982f37ad58cbbadc588486f52e22162220264f84cde619c95a6e0c6eef9c61481b68196bb21555132b714f"
    "1f3e4bfee9c9b9b9c9137793e7c4e1e963e49d85271b94985596d0c6109b9b5e9430b44c5da73565bd0aa71439ed9c9a"
    "34325dd12c6267c8756612dc0390b86790b86c9ebcf393c522ccf330cdc3e43a7f84e2e73fba4389f3ff21d09b8cf550"
    "0624599e538c35b5a4509793a159ddcc3ab669498357066d69ae12119f317464a3a52a26b54a4665647860ad205154b2"
    "2ca9b4dc382a142a2d2ba595fa0c2d255db3245533295ac21659ca910d4b1101a5567e011c5e436428c4d519dd5479b0"
    "c8272b650517815f564d69a10c45d1b89429a6688b3acedeedd97cca6a4d2a9b90eb88363ce391be0f19a550db22e6ab"
    "198a9975c69129c0ef2b59119e05a1abe6b2ddd68f614f481585dc4b8a4561fc392a9571052d9d5665f2a2787c825a21"
    "ec5c223f54d1dca76a6bfa0a0653cd09d540d07563034693e7164554736ea3b2a097d55251d556c85756b4256b1952d7"
    "576a55f2541018f257240b213329a06ba70c4933a592456ebd6691bfca8f6559a396aa1d7a0c8d06a5e51a8578ba1f2e"
    "97312edf0e5e3a5e2b9737c8cf558487025cb1f71cbd7037ad291433f4ec82ae5bd965c9902f490636ab6e59552a358a"
    "a384a9e45ac9ca96aab5acb4a052d454ac89e6ddf19a6545a952c0b424c3b2a3d7625a97e5d2650b4b3237b412f92c9d"
    "9f22f2ae49e59a42436b8a26eb46765d9570053626cf4aaa5cce562cd9b473253b397daa9e36a3ff77979cac2c4ab5b2"
    "45de4bc2a78810b7b3ad4594796462423ba137ae1c7a923df4d044e1c1cc82545ac1bc9903195959cff467f8a34a2d8b"
    "133c808794222a166a4ba85a96cc0191e866ad62660e2c220795fe4c45d506a4aa9a39b06fa43f632e4b0343e8325818"
    "960aa343fb46246570ffe84869ffe8e8d0705e5edc7f9734b27f786478445adc57c80fe531ea9a6298980c9d46b3fbb2"
    "c30348d5cca7c9d5c2aaddac33ea489f8f7c8c3a59e33771fd8ae7d924bb72c5f37ad2d5723dcc5a9e0bb1d6bf427f2b"
    "d175f54acb2b115fc76aafe743fc23cf3cbb3b0ce719bf2d69cbdd496afc781dc9df9aaca4fd8d88cb4e47f26f459793"
    "f677155e6e6b7affa8cbfa7749fefe50ff36c9df35ebdf27f9bb46fd1b259faffe9dd247b7bf55b2b4dd867faf743b3a"
    "ff5f97c5ec6f5afcfb882b6dcfc5bf677ad2ce7c49fb85868fc3ff57f63a3aff9fd91db3db70bf7d8e9dff4fcd07e43a"
    "ffa6fa2f504b01021403140000000800000021005de9b2a30b0c00008c1500000b000000000000000000000080010000"
    "0000636c61737365732e646578504b0506000000000100010039000000340c00000000"
)


def files():
    jar = bytes.fromhex(JAR_HEX)
    if (hashlib.sha256(JAVA_SOURCE.encode()).hexdigest() != SOURCE_SHA256
            or hashlib.sha256(jar).hexdigest() != JAR_SHA256):
        raise RuntimeError('Rebuild the offline FindDevice storage asset.')
    return {'find-storage.jar': jar}
