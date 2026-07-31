using System;
using NUnit.Framework;

namespace CerebroVR.Core.Tests
{
    /// <summary>共享 <see cref="Result{T,E}"/> 的示例测试（design.md 错误处理原则 2）。</summary>
    [TestFixture]
    public sealed class ResultTests
    {
        [Test]
        public void Ok_ExposesValue_AndRejectsErrorAccess()
        {
            var ok = Result.Ok<int, string>(42);

            Assert.That(ok.IsOk, Is.True);
            Assert.That(ok.IsErr, Is.False);
            Assert.That(ok.Value, Is.EqualTo(42));
            Assert.That(ok.ValueOr(0), Is.EqualTo(42));
            Assert.Throws<InvalidOperationException>(() => _ = ok.Error);
        }

        [Test]
        public void Err_ExposesError_AndRejectsValueAccess()
        {
            var err = Result.Err<int, string>("boom");

            Assert.That(err.IsErr, Is.True);
            Assert.That(err.Error, Is.EqualTo("boom"));
            Assert.That(err.ValueOr(-1), Is.EqualTo(-1));
            Assert.Throws<InvalidOperationException>(() => _ = err.Value);
        }

        [Test]
        public void TryGetValue_ReportsBranch()
        {
            Assert.That(Result.Ok<int, string>(1).TryGetValue(out var okValue, out _), Is.True);
            Assert.That(okValue, Is.EqualTo(1));

            Assert.That(Result.Err<int, string>("e").TryGetValue(out _, out var error), Is.False);
            Assert.That(error, Is.EqualTo("e"));
        }

        [Test]
        public void Map_AndThen_MapErr_ShortCircuitOnError()
        {
            var ok = Result.Ok<int, string>(2);
            var err = Result.Err<int, string>("bad");

            Assert.That(ok.Map(x => x * 2).Value, Is.EqualTo(4));
            Assert.That(err.Map(x => x * 2).Error, Is.EqualTo("bad"));
            Assert.That(ok.AndThen(x => Result.Ok<string, string>($"v{x}")).Value, Is.EqualTo("v2"));
            Assert.That(err.AndThen(x => Result.Ok<string, string>($"v{x}")).Error, Is.EqualTo("bad"));
            Assert.That(err.MapErr(e => e.Length).Error, Is.EqualTo(3));
            Assert.That(ok.Match(v => v.ToString(), e => e), Is.EqualTo("2"));
            Assert.That(err.Match(v => v.ToString(), e => e), Is.EqualTo("bad"));
        }

        [Test]
        public void UnitResult_RepresentsSuccessWithoutValue()
        {
            var ok = Result.Ok<string>();

            Assert.That(ok.IsOk, Is.True);
            Assert.That(ok.Value, Is.EqualTo(Unit.Value));
        }
    }
}
