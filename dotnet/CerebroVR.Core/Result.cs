using System;

namespace CerebroVR.Core
{
    /// <summary>
    /// 空值占位类型，用于 <c>Result&lt;Unit, E&gt;</c>（「成功但无返回值」）。
    /// </summary>
    public readonly struct Unit : IEquatable<Unit>
    {
        public static readonly Unit Value = default;

        public bool Equals(Unit other) => true;

        public override bool Equals(object? obj) => obj is Unit;

        public override int GetHashCode() => 0;

        public override string ToString() => "()";
    }

    /// <summary>
    /// 结果类型：可预期失败（校验、解析、写库）以返回值表达，不用异常穿透
    /// （design.md「错误处理 / 处理原则 2」）。Python 侧对应 <c>Result[T, E]</c>。
    /// </summary>
    public readonly struct Result<T, E>
    {
        private readonly T _value;
        private readonly E _error;

        private Result(bool isOk, T value, E error)
        {
            IsOk = isOk;
            _value = value;
            _error = error;
        }

        /// <summary>是否为成功结果。</summary>
        public bool IsOk { get; }

        /// <summary>是否为失败结果。</summary>
        public bool IsErr => !IsOk;

        /// <summary>成功值；失败时访问抛 <see cref="InvalidOperationException"/>。</summary>
        public T Value => IsOk
            ? _value
            : throw new InvalidOperationException($"Result 处于失败状态，无法取 Value：{_error}");

        /// <summary>失败值；成功时访问抛 <see cref="InvalidOperationException"/>。</summary>
        public E Error => IsOk
            ? throw new InvalidOperationException("Result 处于成功状态，无法取 Error")
            : _error;

        public static Result<T, E> Ok(T value) => new Result<T, E>(true, value, default!);

        public static Result<T, E> Err(E error) => new Result<T, E>(false, default!, error);

        /// <summary>成功时取出值；失败时取出错误。两个 out 参数恰有一个有意义。</summary>
        public bool TryGetValue(out T value, out E error)
        {
            value = _value;
            error = _error;
            return IsOk;
        }

        /// <summary>成功值取不到时回落到 <paramref name="fallback"/>。</summary>
        public T ValueOr(T fallback) => IsOk ? _value : fallback;

        /// <summary>映射成功值，错误原样透传。</summary>
        public Result<TNext, E> Map<TNext>(Func<T, TNext> mapper)
        {
            if (mapper == null)
            {
                throw new ArgumentNullException(nameof(mapper));
            }

            return IsOk ? Result<TNext, E>.Ok(mapper(_value)) : Result<TNext, E>.Err(_error);
        }

        /// <summary>映射错误值，成功值原样透传。</summary>
        public Result<T, ENext> MapErr<ENext>(Func<E, ENext> mapper)
        {
            if (mapper == null)
            {
                throw new ArgumentNullException(nameof(mapper));
            }

            return IsOk ? Result<T, ENext>.Ok(_value) : Result<T, ENext>.Err(mapper(_error));
        }

        /// <summary>串接下一步可能失败的运算。</summary>
        public Result<TNext, E> AndThen<TNext>(Func<T, Result<TNext, E>> next)
        {
            if (next == null)
            {
                throw new ArgumentNullException(nameof(next));
            }

            return IsOk ? next(_value) : Result<TNext, E>.Err(_error);
        }

        /// <summary>两分支收敛到同一类型。</summary>
        public TOut Match<TOut>(Func<T, TOut> onOk, Func<E, TOut> onErr)
        {
            if (onOk == null)
            {
                throw new ArgumentNullException(nameof(onOk));
            }

            if (onErr == null)
            {
                throw new ArgumentNullException(nameof(onErr));
            }

            return IsOk ? onOk(_value) : onErr(_error);
        }

        public override string ToString() => IsOk ? $"Ok({_value})" : $"Err({_error})";
    }

    /// <summary>类型推断友好的 <see cref="Result{T,E}"/> 工厂。</summary>
    public static class Result
    {
        public static Result<T, E> Ok<T, E>(T value) => Result<T, E>.Ok(value);

        public static Result<T, E> Err<T, E>(E error) => Result<T, E>.Err(error);

        public static Result<Unit, E> Ok<E>() => Result<Unit, E>.Ok(Unit.Value);
    }
}
