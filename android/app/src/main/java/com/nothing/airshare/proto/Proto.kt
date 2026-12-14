package com.nothing.airshare.proto

import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.DataInputStream
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.math.BigInteger
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.GeneralSecurityException
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Nothing AirShare wire protocol v2 ("NAS2"): a SPAKE2 handshake keyed by the
 * pairing PIN, then AES-256-GCM frames. Byte-for-byte compatible with the Mac's
 * airshare_proto.py — see PROTOCOL.md. No Android classes here, so it is covered by
 * plain JVM unit tests (ProtoTest) using the same vectors as the Python tests.
 */
object Proto {
    val MAGIC = byteArrayOf('N'.code.toByte(), 'A'.code.toByte(), 'S'.code.toByte(), '2'.code.toByte())
    const val VERSION = 2

    const val PURPOSE_SESSION = 1
    const val PURPOSE_FILE = 2

    const val STATUS_OK = 0
    const val STATUS_UNSUPPORTED = 1
    const val STATUS_BAD_AUTH = 2
    const val STATUS_BUSY = 3

    /** RFC 3526 2048-bit MODP group: safe prime P = 2Q + 1, 2 generates the order-Q subgroup. */
    val P = BigInteger(
        "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD" +
        "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED" +
        "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F" +
        "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B" +
        "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510" +
        "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
    val Q: BigInteger = P.shiftRight(1)
    val G: BigInteger = BigInteger.valueOf(2)
    private val TWO: BigInteger = BigInteger.valueOf(2)  // BigInteger.TWO needs API 33
    const val ELEMENT_LEN = 256
    const val HELLO_LEN = 4 + 2 + ELEMENT_LEN
    const val PROOF_LEN = 32

    const val FRAME_JSON = 0x01
    const val FRAME_MOVE = 0x02
    const val FRAME_SCROLL = 0x03
    const val FRAME_DATA = 0x04

    const val TAG_LEN = 16
    const val MAX_BODY = 16 * 1024 * 1024

    /** Shared with the Mac so neither side sends what the other would drop. */
    const val MAX_CLIP_TEXT_BYTES = 1_000_000
    const val MAX_CLIP_IMAGE_BYTES = 8_000_000
    const val FILE_CHUNK = 256 * 1024
    /** The whole handshake must finish in this time, not just each read. */
    const val HANDSHAKE_TIMEOUT_MS = 10_000
    @Volatile internal var handshakeTimeoutMs = HANDSHAKE_TIMEOUT_MS  // shortened by tests

    private val random = SecureRandom()

    private fun ascii(s: String) = s.toByteArray(Charsets.US_ASCII)

    fun hmac(key: ByteArray, vararg parts: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        for (p in parts) mac.update(p)
        return mac.doFinal()
    }

    /** HKDF-Expand (SHA-256, empty info). */
    fun expand(prk: ByteArray, length: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        var block = ByteArray(0)
        var counter = 1
        while (out.size() < length) {
            block = hmac(prk, block, byteArrayOf(counter.toByte()))
            out.write(block)
            counter++
        }
        return out.toByteArray().copyOf(length)
    }

    private fun toInt(bytes: ByteArray) = BigInteger(1, bytes)

    fun elementBytes(value: BigInteger): ByteArray {
        val raw = value.toByteArray()
        val src = if (raw.size > ELEMENT_LEN) raw.copyOfRange(raw.size - ELEMENT_LEN, raw.size) else raw
        return ByteArray(ELEMENT_LEN).also { System.arraycopy(src, 0, it, ELEMENT_LEN - src.size, src.size) }
    }

    private fun hashToGroup(label: String): BigInteger =
        toInt(expand(hmac(ascii("NAS2 SPAKE2 generator"), ascii(label)), ELEMENT_LEN + 8)).mod(P).modPow(TWO, P)  // squaring lands in the order-Q subgroup

    val M: BigInteger = hashToGroup("M")
    val N: BigInteger = hashToGroup("N")

    /** In the prime-order subgroup and not degenerate (blocks small-subgroup tricks). */
    fun validElement(v: BigInteger): Boolean =
        v > BigInteger.ONE && v < P.subtract(BigInteger.ONE) && v.modPow(Q, P) == BigInteger.ONE

    /**
     * What the PIN contributes to SPAKE2. The powers of M and N by w are computed
     * once, so w never appears in a per-connection exponentiation a peer could time.
     */
    class PinSecret(pin: String) {
        val w: BigInteger = toInt(expand(hmac(ascii("NAS2 SPAKE2 w"), pin.toByteArray(Charsets.UTF_8)), ELEMENT_LEN + 8)).mod(Q)
        val wBytes: ByteArray = elementBytes(w)
        val mW: BigInteger = M.modPow(w, P)
        val nW: BigInteger = N.modPow(w, P)
        val mWInv: BigInteger = M.modPow(Q.subtract(w), P)
        val nWInv: BigInteger = N.modPow(Q.subtract(w), P)
    }

    private val secretLock = Any()
    private var cachedPin: String? = null
    private var cachedSecret: PinSecret? = null

    /** The PIN's SPAKE2 secret; a few big exponentiations, so it is cached. */
    fun pinSecret(pin: String): PinSecret = synchronized(secretLock) {
        val cached = cachedSecret
        if (pin == cachedPin && cached != null) return cached
        return PinSecret(pin).also { cachedPin = pin; cachedSecret = it }
    }

    private fun randomScalar(): BigInteger =
        BigInteger(Q.bitLength() + 64, random).mod(Q.subtract(BigInteger.ONE)).add(BigInteger.ONE)

    fun clientElement(secret: PinSecret, x: BigInteger): BigInteger = G.modPow(x, P).multiply(secret.mW).mod(P)

    fun serverElement(secret: PinSecret, y: BigInteger): BigInteger = G.modPow(y, P).multiply(secret.nW).mod(P)

    class Keys(val confirmClient: ByteArray, val confirmServer: ByteArray, val c2s: ByteArray, val s2c: ByteArray)

    private fun len8(data: ByteArray): ByteArray =
        ByteBuffer.allocate(8 + data.size).order(ByteOrder.LITTLE_ENDIAN).putLong(data.size.toLong()).put(data).array()

    /** Keys from the RFC 9382-style transcript: headers, both shares, the shared element and w. */
    fun deriveKeys(secret: PinSecret, clientHello: ByteArray, serverHello: ByteArray, shared: BigInteger): Keys {
        val digest = MessageDigest.getInstance("SHA-256")
        digest.update(ascii("NAS2 SPAKE2"))
        for (part in listOf(clientHello.copyOfRange(0, 6), serverHello.copyOfRange(0, 6),
                clientHello.copyOfRange(6, HELLO_LEN), serverHello.copyOfRange(6, HELLO_LEN),
                elementBytes(shared), secret.wBytes)) {
            digest.update(len8(part))
        }
        val main = digest.digest()
        return Keys(hmac(main, ascii("NAS2 confirm client")), hmac(main, ascii("NAS2 confirm server")),
            hmac(main, ascii("NAS2 key c2s")), hmac(main, ascii("NAS2 key s2c")))
    }

    private fun streams(socket: Socket) = Pair(
        DataInputStream(BufferedInputStream(socket.getInputStream(), 64 * 1024)),
        BufferedOutputStream(socket.getOutputStream(), 64 * 1024),
    )

    /** readFully, but the deadline covers the whole read, not each chunk. */
    private fun readFully(socket: Socket, input: InputStream, buf: ByteArray, off: Int, len: Int, deadline: Long) {
        var got = 0
        while (got < len) {
            val remaining = deadline - System.nanoTime() / 1_000_000
            if (remaining <= 0) throw SocketTimeoutException("handshake took too long")
            socket.soTimeout = remaining.toInt().coerceAtLeast(1)
            val r = input.read(buf, off + got, len - got)
            if (r < 0) throw EOFException("connection closed after $got/$len bytes")
            got += r
        }
    }

    private fun deadline() = System.nanoTime() / 1_000_000 + handshakeTimeoutMs

    /** Connect as the initiator. Throws [AuthException] on a PIN mismatch. */
    fun clientHandshake(socket: Socket, secret: PinSecret, purpose: Int, x: BigInteger? = null): SecureChannel {
        val previous = socket.soTimeout
        val deadline = deadline()
        try {
            val (input, output) = streams(socket)
            val scalar = x ?: randomScalar()
            val clientHello = MAGIC + byteArrayOf(VERSION.toByte(), purpose.toByte()) + elementBytes(clientElement(secret, scalar))
            output.write(clientHello)
            output.flush()
            val serverHello = ByteArray(HELLO_LEN)
            try {
                readFully(socket, input, serverHello, 0, HELLO_LEN, deadline)
            } catch (e: EOFException) {
                throw PeerClosedException("peer closed the connection during the handshake")
            } catch (e: SocketTimeoutException) {
                throw e
            } catch (e: SocketException) {
                throw PeerClosedException("peer reset the connection during the handshake")
            }
            if (!serverHello.copyOfRange(0, 4).contentEquals(MAGIC)) {
                throw VersionException("peer is not an AirShare v2.11+ app")
            }
            val status = serverHello[5].toInt() and 0xff
            if (serverHello[4].toInt() != VERSION || status == STATUS_UNSUPPORTED) {
                throw VersionException("peer speaks protocol version ${serverHello[4]}")
            }
            when (status) {
                STATUS_OK -> {}
                STATUS_BUSY -> throw BusyException("too many failed attempts; peer asked us to wait")
                STATUS_BAD_AUTH -> throw AuthException("the other device rejected the handshake")
                else -> throw ProtocolException("unexpected handshake status $status")
            }
            val yElem = toInt(serverHello.copyOfRange(6, HELLO_LEN))
            if (!validElement(yElem)) throw AuthException("the other device sent an invalid key share")
            val shared = yElem.multiply(secret.nWInv).mod(P).modPow(scalar, P)
            val keys = deriveKeys(secret, clientHello, serverHello, shared)
            val proof = hmac(keys.confirmClient, clientHello, serverHello)
            output.write(proof)
            output.flush()
            val finish = ByteArray(1 + PROOF_LEN)
            readFully(socket, input, finish, 0, finish.size, deadline)
            when (finish[0].toInt() and 0xff) {
                STATUS_OK -> {}
                STATUS_BAD_AUTH -> throw AuthException("the other device has a different PIN")
                else -> throw ProtocolException("unexpected handshake status ${finish[0]}")
            }
            val expected = hmac(keys.confirmServer, clientHello, serverHello, proof)
            if (!MessageDigest.isEqual(finish.copyOfRange(1, finish.size), expected)) {
                throw AuthException("the other device could not prove it knows the PIN")
            }
            return SecureChannel(socket, input, output, keys.c2s, keys.s2c)
        } finally {
            if (!socket.isClosed) socket.soTimeout = previous
        }
    }

    /**
     * Run the responder side. A null [secret] (not paired yet) can never
     * authenticate anyone. Returns the channel and the client's purpose.
     */
    fun serverHandshake(
        socket: Socket,
        secret: PinSecret?,
        purposes: Set<Int> = setOf(PURPOSE_FILE),
        busy: Boolean = false,
        y: BigInteger? = null,
    ): Pair<SecureChannel, Int> {
        val previous = socket.soTimeout
        val deadline = deadline()
        val zero = ByteArray(ELEMENT_LEN)
        try {
            val (input, output) = streams(socket)
            val clientHello = ByteArray(HELLO_LEN)
            readFully(socket, input, clientHello, 0, 4, deadline)
            if (!clientHello.copyOfRange(0, 4).contentEquals(MAGIC)) {
                throw VersionException("client is not an AirShare v2.11+ app")
            }
            readFully(socket, input, clientHello, 4, HELLO_LEN - 4, deadline)
            val purpose = clientHello[5].toInt() and 0xff

            fun reply(status: Int) {
                output.write(MAGIC + byteArrayOf(VERSION.toByte(), status.toByte()) + zero)
                output.flush()
            }
            if (clientHello[4].toInt() != VERSION || purpose !in purposes) {
                reply(STATUS_UNSUPPORTED)
                throw VersionException("client sent version ${clientHello[4]}, purpose $purpose")
            }
            if (busy) {
                reply(STATUS_BUSY)
                throw BusyException("refused: too many failed attempts from this address")
            }
            val xElem = toInt(clientHello.copyOfRange(6, HELLO_LEN))
            if (secret == null || !validElement(xElem)) {
                reply(STATUS_BAD_AUTH)
                throw AuthException(if (secret == null) "not paired yet" else "client sent an invalid key share")
            }
            val scalar = y ?: randomScalar()
            val serverHello = MAGIC + byteArrayOf(VERSION.toByte(), STATUS_OK.toByte()) + elementBytes(serverElement(secret, scalar))
            output.write(serverHello)
            output.flush()
            val shared = xElem.multiply(secret.mWInv).mod(P).modPow(scalar, P)
            val keys = deriveKeys(secret, clientHello, serverHello, shared)
            val proof = ByteArray(PROOF_LEN)
            readFully(socket, input, proof, 0, PROOF_LEN, deadline)
            if (!MessageDigest.isEqual(proof, hmac(keys.confirmClient, clientHello, serverHello))) {
                output.write(byteArrayOf(STATUS_BAD_AUTH.toByte()) + ByteArray(PROOF_LEN))
                output.flush()
                throw AuthException("client used a different PIN")
            }
            output.write(byteArrayOf(STATUS_OK.toByte()) + hmac(keys.confirmServer, clientHello, serverHello, proof))
            output.flush()
            return Pair(SecureChannel(socket, input, output, keys.s2c, keys.c2s), purpose)
        } finally {
            if (!socket.isClosed) socket.soTimeout = previous
        }
    }

    fun hex(bytes: ByteArray): String {
        val chars = "0123456789abcdef"
        val sb = StringBuilder(bytes.size * 2)
        for (b in bytes) {
            sb.append(chars[(b.toInt() shr 4) and 0xf]).append(chars[b.toInt() and 0xf])
        }
        return sb.toString()
    }

    // ── File transfer (purpose 2) ────────────────────────────────────────────

    enum class Outcome { SAVED, DECLINED, FAILED }

    class TransferResult(val outcome: Outcome, val detail: String) {
        val ok get() = outcome == Outcome.SAVED
        override fun toString() = "TransferResult($outcome, $detail)"
    }

    /** Read until [want] bytes or end of stream; returns the count (0 at EOF). */
    private fun readUpTo(input: InputStream, buf: ByteArray, want: Int): Int {
        var got = 0
        while (got < want) {
            val r = input.read(buf, got, want - got)
            if (r < 0) break
            got += r
        }
        return got
    }

    /**
     * Offer [size] bytes from [input] and stream them if the receiver accepts.
     * SAVED is only returned once the receiver verified the SHA-256 and stored the
     * file. Network/protocol problems throw (so callers can fall back to ADB).
     */
    fun sendFile(
        channel: SecureChannel,
        input: InputStream,
        name: String,
        size: Long,
        sender: String,
        approvalTimeoutMs: Int = 130_000,
        ioTimeoutMs: Int = 60_000,
        onProgress: ((sent: Long, total: Long) -> Unit)? = null,
    ): TransferResult {
        channel.sendJson(JSONObject().put("type", "offer").put("name", name).put("size", size).put("sender", sender))
        channel.socket.soTimeout = approvalTimeoutMs
        val reply = channel.recvJson()
        when (reply.optString("type")) {
            "accept" -> {}
            "decline" -> return TransferResult(Outcome.DECLINED, reply.optString("reason", "user"))
            else -> throw ProtocolException("unexpected reply to offer: ${reply.optString("type")}")
        }
        channel.socket.soTimeout = ioTimeoutMs
        val digest = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(FILE_CHUNK)
        var sent = 0L
        while (sent < size) {
            val n = readUpTo(input, buf, minOf(FILE_CHUNK.toLong(), size - sent).toInt())
            if (n == 0) {
                channel.sendJson(JSONObject().put("type", "abort").put("reason", "source ended early"))
                throw ProtocolException("source ended after $sent/$size bytes")
            }
            digest.update(buf, 0, n)
            channel.send(FRAME_DATA, buf, 0, n)
            sent += n
            onProgress?.invoke(sent, size)
        }
        if (input.read() != -1) {
            // The source is longer than declared (it changed while we sent it), so
            // what arrived is truncated: tell the receiver to discard it.
            channel.sendJson(JSONObject().put("type", "abort").put("reason", "source changed while sending"))
            throw ProtocolException("source is larger than its declared size")
        }
        channel.sendJson(JSONObject().put("type", "done").put("sha256", hex(digest.digest())))
        val result = channel.recvJson()
        return if (result.optString("type") == "saved") {
            TransferResult(Outcome.SAVED, result.optString("name", name))
        } else {
            TransferResult(Outcome.FAILED, result.optString("reason", "receiver error"))
        }
    }

    /**
     * After answering "accept": read exactly [size] bytes of DATA frames into [out],
     * then the sender's "done", and verify its SHA-256. Throws if anything is off;
     * the caller replies "saved"/"error" once the file is stored.
     */
    fun receiveFileData(
        channel: SecureChannel,
        size: Long,
        out: OutputStream,
        ioTimeoutMs: Int = 60_000,
        onProgress: ((received: Long, total: Long) -> Unit)? = null,
    ): String {
        channel.socket.soTimeout = ioTimeoutMs
        val digest = MessageDigest.getInstance("SHA-256")
        var received = 0L
        while (true) {
            val frame = channel.recv()
            if (frame.type == FRAME_DATA) {
                received += frame.length
                if (received > size) throw ProtocolException("sender sent more data than it offered")
                digest.update(frame.buffer, frame.offset, frame.length)
                out.write(frame.buffer, frame.offset, frame.length)
                onProgress?.invoke(received, size)
                continue
            }
            if (frame.type != FRAME_JSON) throw ProtocolException("unexpected frame type ${frame.type} during transfer")
            val msg = frame.json()
            when (msg.optString("type")) {
                "abort" -> throw ProtocolException("sender aborted: ${msg.optString("reason")}")
                "done" -> {}
                else -> throw ProtocolException("unexpected message ${msg.optString("type")} during transfer")
            }
            if (received != size) throw ProtocolException("received $received/$size bytes")
            val actual = hex(digest.digest())
            val claimed = msg.optString("sha256", "")
            if (!MessageDigest.isEqual(claimed.toByteArray(Charsets.UTF_8), actual.toByteArray(Charsets.UTF_8))) {
                throw ProtocolException("checksum mismatch — file corrupted in transit")
            }
            return actual
        }
    }
}

/** One decrypted frame; the body is buffer[offset until offset + length]. */
class Frame(val type: Int, val buffer: ByteArray, val offset: Int, val length: Int) {
    fun body(): ByteArray = buffer.copyOfRange(offset, offset + length)
    fun text(): String = String(buffer, offset, length, Charsets.UTF_8)
    fun json(): JSONObject = try {
        JSONObject(text())
    } catch (e: Exception) {
        throw ProtocolException("malformed JSON frame: ${e.message}")
    }
}

/**
 * AES-256-GCM framed channel (see PROTOCOL.md). [send] is thread-safe; [recv] must
 * only be called from a single reader thread.
 */
class SecureChannel internal constructor(
    val socket: Socket,
    private val input: DataInputStream,
    private val output: OutputStream,
    sendKey: ByteArray,
    recvKey: ByteArray,
) {
    private val sendKeySpec = SecretKeySpec(sendKey, "AES")
    private val recvKeySpec = SecretKeySpec(recvKey, "AES")
    private val encCipher: Cipher = Cipher.getInstance("AES/GCM/NoPadding")
    private val decCipher: Cipher = Cipher.getInstance("AES/GCM/NoPadding")
    private val sendLock = Any()
    private var sendSeq = 0L
    private var recvSeq = 0L

    private fun nonce(seq: Long) = ByteBuffer.allocate(12).putInt(0).putLong(seq).array()

    fun send(type: Int, body: ByteArray, offset: Int = 0, length: Int = body.size) {
        require(length <= Proto.MAX_BODY) { "frame body too large ($length bytes)" }
        val header = ByteBuffer.allocate(4).putInt(1 + length + Proto.TAG_LEN).array()
        val plain = ByteArray(1 + length)
        plain[0] = type.toByte()
        System.arraycopy(body, offset, plain, 1, length)
        synchronized(sendLock) {
            encCipher.init(Cipher.ENCRYPT_MODE, sendKeySpec, GCMParameterSpec(Proto.TAG_LEN * 8, nonce(sendSeq)))
            encCipher.updateAAD(header)
            val sealed = encCipher.doFinal(plain)
            sendSeq++
            output.write(header)
            output.write(sealed)
            output.flush()
        }
    }

    fun sendJson(obj: JSONObject) = send(Proto.FRAME_JSON, obj.toString().toByteArray(Charsets.UTF_8))

    /** Next frame. Throws [ProtocolException] if it was modified, replayed or reordered. */
    fun recv(): Frame {
        val n = input.readInt()
        if (n < 1 + Proto.TAG_LEN || n > 1 + Proto.MAX_BODY + Proto.TAG_LEN) {
            throw ProtocolException("bad frame length $n")
        }
        val sealed = ByteArray(n)
        input.readFully(sealed)
        val header = ByteBuffer.allocate(4).putInt(n).array()
        val plain = try {
            decCipher.init(Cipher.DECRYPT_MODE, recvKeySpec, GCMParameterSpec(Proto.TAG_LEN * 8, nonce(recvSeq)))
            decCipher.updateAAD(header)
            decCipher.doFinal(sealed)
        } catch (e: GeneralSecurityException) {
            throw ProtocolException("frame failed authentication")
        }
        recvSeq++
        return Frame(plain[0].toInt() and 0xff, plain, 1, plain.size - 1)
    }

    /** Next frame, which must be a JSON object. */
    fun recvJson(): JSONObject {
        val frame = recv()
        if (frame.type != Proto.FRAME_JSON) throw ProtocolException("expected a JSON frame, got type ${frame.type}")
        return frame.json()
    }

    fun close() {
        try { socket.close() } catch (_: IOException) {}
    }
}

open class ProtocolException(message: String) : IOException(message)

/** The two devices don't share the same PIN. */
class AuthException(message: String) : ProtocolException(message)

/** The peer doesn't speak NAS2 (an app older than v2.11). */
open class VersionException(message: String) : ProtocolException(message)

/** The peer hung up mid-handshake: an old app — or a flaky network. */
class PeerClosedException(message: String) : VersionException(message)

/** The peer is rate-limiting us after repeated wrong-PIN attempts. */
class BusyException(message: String) : ProtocolException(message)
